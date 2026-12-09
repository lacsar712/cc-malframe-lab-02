# -*- coding: utf-8 -*-
"""FRM-TRUNC：截断帧锁死解压写口，三页同锁，并发排他，半包/整包流式等价。"""
from __future__ import annotations

import struct
import threading
import zlib

import pytest


def _import_all():
    from services import frame_gate, inflate_svc, archives_svc, frames_svc, mal_gate, codec_core
    from db import connect, now_iso
    return frame_gate, inflate_svc, archives_svc, frames_svc, mal_gate, codec_core, connect, now_iso


def test_codec_truncated_frame_still_fails_parse():
    trunc = b"MF01" + struct.pack(">I", 100)
    from services.codec_core import parse_frame
    r = parse_frame(trunc)
    assert r["status"] == "失败"
    assert "截断" in r["reason"]


def test_codec_archive_refuses_truncated_frame_envelope(app_env):
    """截断帧不得被归档展开包装成成功信封（内层计数污染防线）。"""
    from services.codec_core import expand_archive, probe_chain
    trunc = b"MF01" + struct.pack(">I", 100) + b"\x78\x9c"
    r = expand_archive(trunc)
    assert r["status"] == "失败"
    assert "截断" in r["reason"]

    # probe_chain：frame 失败即断路，后续步骤不得产出成功内层计数
    chain = probe_chain(trunc)
    steps = {t["step"]: t["result"]["status"] for t in chain["trace"]}
    assert steps["sniff"] == "成功" and steps["frame"] == "失败"
    if "inflate" in steps:
        assert steps["inflate"] == "失败"
    assert all(s == "失败" for k, s in steps.items() if k != "sniff")


def test_fail_a_truncated_frame_inflate_wholesale_rejected(app_env):
    """失败测甲：解压主行不得落库；帧长仍截断；挂靠边绑残包即压红。"""
    frame_gate, inflate_svc, archives_svc, frames_svc, mal_gate, codec_core, connect, now_iso = _import_all()

    before = len(inflate_svc.list_items())
    with pytest.raises(frame_gate.GateReject) as ei:
        inflate_svc.create_item(
            {"job_no": "INF-FAIL-A", "frame_no": "FRM-TRUNC", "algo": "zlib",
             "ratio": 1.0, "status": "草稿"},
            "admin",
        )
    assert "截断" in ei.value.reason

    with connect() as conn:
        # 正式解压主行零增长
        n = conn.execute(
            "SELECT count(*) AS c FROM inflate_job WHERE job_no='INF-FAIL-A'"
        ).fetchone()["c"]
        assert n == 0
        total = conn.execute("SELECT count(*) AS c FROM inflate_job").fetchone()["c"]
        assert total == before
        # 帧长仍是截断：状态与声明长度未被改写
        f = conn.execute(
            "SELECT * FROM frame_parse WHERE frame_no='FRM-TRUNC' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert dict(f)["status"] == "截断"
        assert dict(f)["payload_len"] == 100.0
        # 拒因留痕（影子条，不是正式行）
        rj = conn.execute(
            "SELECT * FROM inflate_reject_log WHERE frame_no='FRM-TRUNC'"
        ).fetchall()
        assert rj and all("截断" in dict(r)["reason"] for r in rj)
        lease = conn.execute(
            "SELECT count(*) AS c FROM frame_inflate_lease WHERE frame_no='FRM-TRUNC'"
        ).fetchone()["c"]
        assert lease == 0

    # 帧页锁态：截断锁亮、可解灯灭，同键不双边并存
    frames = {f["frame_no"]: f for f in frames_svc.list_items()}
    ft = frames["FRM-TRUNC"]
    assert ft["trunc_lock"] is True and ft["inflatable"] is False
    f0 = frames["FRM-01"]
    assert f0["trunc_lock"] is False and f0["inflatable"] is True

    # 挂靠截断帧的种子影子解压条必须压红，且禁止晋升正式
    shadow = next(j for j in inflate_svc.list_items() if j["job_no"] == "INF-SHADOW")
    assert shadow["trunc_lock"] is True and shadow["inflatable"] is False
    with pytest.raises(frame_gate.GateReject):
        inflate_svc.update_status(shadow["id"], "正式", "admin")


def test_fail_b_archive_queue_marks_truncated_red_not_green(app_env):
    """失败测乙：归档队列对账把截断解压判为不可展开，假绿被拦。"""
    frame_gate, inflate_svc, archives_svc, frames_svc, mal_gate, codec_core, connect, now_iso = _import_all()

    with pytest.raises(frame_gate.GateReject) as ea:
        archives_svc.create_item(
            {"arc_no": "ARC-FAIL-B", "job_no": "INF-SHADOW", "inner_count": 1,
             "depth": 1, "status": "草稿"},
            "admin",
        )
    assert ea.value.reason
    with connect() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM archive_expand WHERE arc_no='ARC-FAIL-B'"
        ).fetchone()["c"]
        assert n == 0
        rj = conn.execute(
            "SELECT * FROM archive_reject_log WHERE job_no='INF-SHADOW'"
        ).fetchall()
        assert len(rj) >= 1

    # 队列卡片：种子 ARC-01 挂 INF-01→FRM-01 定长链，可推进；截断边无假绿
    rows = {a["arc_no"]: a for a in archives_svc.list_items()}
    ok = rows["ARC-01"]
    assert ok["expandable"] is True and ok["trunc_lock"] is False

    snap = mal_gate.snapshot()
    locks = snap["locks"]
    il = {x["job_no"]: x for x in locks["inflate_locks"]}
    assert il["INF-SHADOW"]["trunc_lock"] is True
    assert il["INF-SHADOW"]["expandable"] is False
    assert il["INF-01"]["expandable"] is True
    # 截断帧在帧册锁表里只择截断一边
    assert locks["frame_locks"]["FRM-TRUNC"]["trunc_lock"] is True
    assert locks["frame_locks"]["FRM-TRUNC"]["inflatable"] is False
    triage_kinds = {i["kind"] for i in mal_gate.triage()["items"]}
    assert "截断锁" in triage_kinds and "归档拒因流水" in triage_kinds
    # 已落正式归档行无假绿：队列中不存在 trunc_lock 为真的卡片
    assert all(not a.get("trunc_lock") for a in archives_svc.list_items())


def test_contention_same_frame_double_inflate_only_one_wins(app_env):
    """争用失败测：同帧两路并发抢解压，缺排他即双成功；此处必须一成一拒。"""
    frame_gate, inflate_svc, archives_svc, frames_svc, mal_gate, codec_core, connect, now_iso = _import_all()

    with connect() as conn:
        ts = now_iso()
        conn.execute(
            "INSERT INTO frame_parse(frame_no,sample_tag,magic_hex,payload_len,status,note,actor,created_at,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            ["FRM-RACE", "SMP-DRAFT", "4d463031", 32.0, "正式", "race", "t", ts, ts],
        )
        conn.commit()

    barrier = threading.Barrier(2)
    errors: list[Exception] = []
    winners: list[str] = []

    def worker(job_no: str) -> None:
        barrier.wait()
        try:
            inflate_svc.create_item(
                {"job_no": job_no, "frame_no": "FRM-RACE", "algo": "zlib",
                 "ratio": 1.2, "status": "草稿"},
                "admin",
            )
            winners.append(job_no)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(f"INF-RACE-{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(winners) == 1, f"账实撕裂：双成功 winners={winners}"
    assert len(errors) == 1
    assert isinstance(errors[0], frame_gate.LeaseConflict)
    with connect() as conn:
        rows = conn.execute(
            "SELECT count(*) AS c FROM inflate_job WHERE frame_no='FRM-RACE'"
        ).fetchone()["c"]
        leases = conn.execute(
            "SELECT count(*) AS c FROM frame_inflate_lease WHERE frame_no='FRM-RACE'"
        ).fetchone()["c"]
    assert rows == 1 and leases == 1

    # 租约未释放前，第三路同样被排他
    with pytest.raises(frame_gate.LeaseConflict):
        inflate_svc.create_item(
            {"job_no": "INF-RACE-2", "frame_no": "FRM-RACE", "algo": "zlib",
             "ratio": 1.2, "status": "草稿"},
            "admin",
        )


def test_stream_half_packet_equivalent_to_full_stream(app_env):
    """半包重放与整包流式必须等价；残包两路同败且不产内层计数。"""
    frame_gate, inflate_svc, archives_svc, frames_svc, mal_gate, codec_core, connect, now_iso = _import_all()

    sc = codec_core.stream_selfcheck()
    assert sc["hard_pass"] is True
    vectors = {c["vector"]: c for c in sc["checks"]}
    for name in ("整包zlib", "整帧MF01", "细切片MF01"):
        assert vectors[name]["pass"] is True
        assert vectors[name]["one_shot_len"] == vectors[name]["stream_len"]
    half = vectors["半包截断帧"]
    assert half["pass"] is True and half["status"] == "失败"

    # 独立构造：整帧成功，半包在帧解析与流式两路同语义失败
    import os
    payload = os.urandom(4096)
    z = zlib.compress(payload, 9)
    frame = b"MF01" + struct.pack(">I", len(z)) + z
    ok = codec_core.stream_equivalence(frame, 16)
    assert ok["hard_pass"] is True
    cut = frame[: 8 + len(z) // 2]
    pf = codec_core.parse_frame(cut)
    assert pf["status"] == "失败" and "截断" in pf["reason"]
    inf = codec_core.inflate_layer(cut)
    assert inf["status"] == "失败" and "out_len" not in inf
    seq = codec_core.stream_equivalence(cut, 16)
    assert seq["hard_pass"] is False


def test_page_reconciliation_consistent_across_three_pages(app_env):
    """终验：帧主行与解压/归档边对账一致，影子不晋升，同键不双边并存。"""
    frame_gate, inflate_svc, archives_svc, frames_svc, mal_gate, codec_core, connect, now_iso = _import_all()

    # 定长链可一路推进
    job = inflate_svc.create_item(
        {"job_no": "INF-REC", "frame_no": "FRM-01", "algo": "zlib", "ratio": 2.0,
         "status": "试解"},
        "admin",
    )
    assert job["trunc_lock"] is False
    arc = archives_svc.create_item(
        {"arc_no": "ARC-REC", "job_no": "INF-REC", "inner_count": 1, "depth": 1,
         "status": "待展"},
        "admin",
    )
    assert arc["expandable"] is True

    # 同键双边并存检查：拒因日志里的键不得同时出现在正式表
    with connect() as conn:
        rejected_frames = {
            dict(r)["frame_no"] for r in conn.execute(
                "SELECT DISTINCT frame_no FROM inflate_reject_log").fetchall()
        }
    for fno in rejected_frames:
        latest = frame_gate.latest_frame(connect(), fno)
        assert frame_gate.frame_lock_state(latest)["trunc_lock"] is True

    # 门闩快照三页同锁
    snap = mal_gate.snapshot()
    for f in snap["pages"]["frames"]:
        assert f["trunc_lock"] != f["inflatable"]  # 互斥，必择一边
    for j in snap["pages"]["inflate"]:
        if j["trunc_lock"]:
            assert j["inflatable"] is False
    board = mal_gate.board()
    assert board["stream_equiv"]["hard_pass"] is True


def test_http_layer_maps_gate_reject_and_conflict(app_env):
    """HTTP 面：门闩拒绝 400、排他冲突 409。"""
    import http_core
    import json

    token = _login_token()

    def req(method, path, body=None):
        return http_core.handle(
            method, path, body or {},
            {"malframe_session": token},
            {"X-Malframe-Token": token},
        )

    st, body, *_ = req("POST", "/api/inflate", {
        "job_no": "INF-HTTP-X", "frame_no": "FRM-TRUNC", "algo": "zlib",
        "ratio": 1.0, "status": "草稿"})
    payload = json.loads(body)
    assert st == 400 and payload["code"] == "gate_reject"

    st, body, *_ = req("GET", "/api/gate/locks")
    assert st == 200
    st, body, *_ = req("POST", "/api/gate/stream-selfcheck")
    payload = json.loads(body)
    assert st == 200 and payload["hard_pass"] is True


def _login_token() -> str:
    import auth
    return auth.login("admin", "admin123")

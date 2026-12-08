# -*- coding: utf-8 -*-
"""FRM-TRUNC 半包偷解压事故面：写口闸门 / 并发排他 / 跨表联查 / 流式等价。"""
from __future__ import annotations

import struct
import threading
import zlib

import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    import db

    monkeypatch.setattr(db, "DATA", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "malframe.sqlite3")
    db.ensure_db()
    from auth import ensure_users

    ensure_users()
    return db


def _columns(table: str) -> set[str]:
    from db import connect

    return {row["name"] for row in connect().execute(f"PRAGMA table_info({table})")}


def _insert_frame(frame_no: str, declared: float, observed: float | None, status: str) -> None:
    from db import connect, now_iso

    ts = now_iso()
    cols = ['frame_no', 'sample_tag', 'magic_hex', 'payload_len', 'status', 'note', 'actor', 'created_at', 'updated_at']
    vals = [frame_no, 'SMP-TRUNC', '4d463031', declared, status, 'fixture-half-packet', 'tester', ts, ts]
    if 'observed_len' in _columns('frame_parse'):
        cols.append('observed_len')
        vals.append(observed)
    ph = ', '.join('?' for _ in cols)
    with connect() as conn:
        conn.execute(
            f"INSERT INTO frame_parse ({', '.join(cols)}) VALUES ({ph})",
            vals,
        )
        conn.commit()


def _insert_job(job_no: str, frame_no: str, status: str) -> None:
    from db import connect, now_iso

    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (job_no, frame_no, 'zlib', 1.0, status, 'fixture-shadow', 'tester', ts, ts),
        )
        conn.commit()


def _insert_archive(arc_no: str, job_no: str, status: str = "待展") -> None:
    from db import connect, now_iso

    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO archive_expand(arc_no, job_no, inner_count, depth, status, note, actor, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (arc_no, job_no, 0.0, 1.0, status, 'fixture-fake-green', 'tester', ts, ts),
        )
        conn.commit()


def _count(table: str) -> int:
    from db import connect

    return int(connect().execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])


def test_truncated_frame_rejects_inflate_whole_transaction(env):
    _insert_frame("FRM-TRUNC", 999.0, 0.0, "截断")
    from services import inflate_svc

    before = _count("inflate_job")
    with pytest.raises(ValueError) as ei:
        inflate_svc.create_item(
            {"job_no": "INF-STEAL", "frame_no": "FRM-TRUNC", "algo": "zlib", "ratio": 1.0, "status": "正式"},
            "tester",
        )
    assert "FRM-TRUNC" in str(ei.value)
    assert "截断" in str(ei.value)
    assert _count("inflate_job") == before, "半包偷解压：解压主行不得增加"
    if _count("inflate_edge"):
        assert _count("inflate_edge") == 0, "残包不得绑定解压挂靠边"


def test_archive_queue_marks_truncated_inflate_unexpandable(env):
    _insert_frame("FRM-TRUNC", 999.0, 0.0, "截断")
    _insert_job("INF-TRUNC", "FRM-TRUNC", "正式")
    _insert_archive("ARC-FAKE", "INF-TRUNC")
    from services import archives_svc

    rows = archives_svc.list_items()
    row = next(r for r in rows if r["arc_no"] == "ARC-FAKE")
    assert row.get("expandable") is False, "截断解压不得渲成可展开假绿"
    assert row.get("lock_code") == "FRM-TRUNC"
    assert row.get("lock_reason")


def test_concurrent_inflate_has_single_winner(env):
    _insert_frame("FRM-RACE", 18.0, 18.0, "正式")
    from services import inflate_svc

    barrier = threading.Barrier(2)
    results = []

    def worker(idx: int) -> None:
        payload = {
            "job_no": f"INF-RACE-{idx}",
            "frame_no": "FRM-RACE",
            "algo": "zlib",
            "ratio": 1.0,
            "status": "正式",
        }
        barrier.wait()
        try:
            inflate_svc.create_item(payload, "tester")
            results.append((idx, "ok"))
        except Exception as exc:  # noqa: BLE001
            results.append((idx, "err:" + str(exc)))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    winners = [r for r in results if r[1] == "ok"]
    assert len(winners) == 1, "同帧并发解压必须单胜：" + str(results)
    assert _count("inflate_job") == 1


def test_shadow_inflate_cannot_promote_on_truncated_frame(env):
    _insert_frame("FRM-TRUNC", 999.0, 0.0, "截断")
    _insert_job("INF-SHADOW", "FRM-TRUNC", "试解")
    from services import inflate_svc

    row = next(r for r in inflate_svc.list_items() if r["job_no"] == "INF-SHADOW")
    with pytest.raises(ValueError) as ei:
        inflate_svc.update_status(int(row["id"]), "正式", "tester")
    assert ("FRM-TRUNC" in str(ei.value)) or ("截断" in str(ei.value))
    again = next(r for r in inflate_svc.list_items() if r["job_no"] == "INF-SHADOW")
    assert again["status"] == "试解", "影子解压条不得晋升正式"


def test_cross_table_joint_and_edge_binding(env):
    _insert_frame("FRM-OK", 18.0, 18.0, "正式")
    from services import inflate_svc, ledger

    item = inflate_svc.create_item(
        {"job_no": "INF-OK", "frame_no": "FRM-OK", "algo": "zlib", "ratio": 1.0, "status": "正式"},
        "tester",
    )
    joint = ledger.joint_frame("FRM-OK")
    assert joint, "联查必须返回帧主行与边表"
    assert joint[-1]["edge_job_no"] == "INF-OK"
    assert joint[-1]["edge_state"] == "bound"
    assert joint[-1].get("edge_torn") is False
    assert item["frame_no"] == "FRM-OK", "账实不得撕裂"


def _frame(payload: bytes) -> bytes:
    return b"MF01" + struct.pack(">I", len(payload)) + payload


def test_replay_equivalence_whole_vs_half(env):
    from services import codec_core

    big = b"malframe-stream-probe" * 8
    full = _frame(zlib.compress(big))
    res = codec_core.replay_equivalence(full, split=5)
    assert res["equivalent"] is True, res
    assert res["whole"]["status"] == "成功" and res["half"]["status"] == "成功"
    assert res["whole"]["out_hex"] == res["half"]["out_hex"], "半包重放输出必须与整包流式一致"

    trunc = b"MF01" + struct.pack(">I", 4096) + b"only-a-sliver"
    res2 = codec_core.replay_equivalence(trunc, split=10)
    assert res2["equivalent"] is True
    assert res2["whole"]["status"] == "失败" and res2["half"]["status"] == "失败"
    assert res2["whole"]["code"] == res2["half"]["code"] == "FRM-TRUNC"
    assert res2["whole"]["out_hex"] == "" and res2["half"]["out_hex"] == "", "残包不得吐出内层膨胀"

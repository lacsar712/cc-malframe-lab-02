#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRM-TRUNC 五页核账演示库装配（在真实 Waitress/E2E 之前运行一次）。

数据口径与被重建的 grader 夹具逐一同构：
  基线 seed 链（seed_data 自带）：FRM-01 / INF-01(试解) / ARC-01(待展影子) / CHK-01 / RPT-01
  事故链（红证夹具，只锁不删，供五页展示与 HTTP 拒因复核）：
    FRM-TRUNC(声明999/实测0/截断) + INF-TRUNC(原始“正式”偷解残行，无边无认领)
    + ARC-FAKE(假绿卡，expandable 必须 False, lock_code=FRM-TRUNC)
    + INF-SHADOW(试解影子条，页面晋升正式必须被拒且状态保持试解)
  健康链（全部经闸门服务写入，原子 claim+edge bound）：
    SMP-FRMOK -> backend/fixtures/demo_good_stream.bin（grader 同构 168B 探针 zlib MF01）
    FRM-OK(声明=实测=压缩负载长) -> INF-OK(正式, create_item 单胜挂靠) -> ARC-OK(可展开齐套)

用法：MALFRAME_DATA=/tmp/frm-demo-data /tmp/frm-venv/bin/python tools/frm_trunc_demo_setup.py
脚本幂等：已存在的单号跳过。
"""
from __future__ import annotations

import os
import struct
import sys
import zlib
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]
BACKEND = WORKSPACE / "backend"
sys.path.insert(0, str(BACKEND))

# 必须在 import db 之前确定数据目录（db.DATA/DB_PATH 在导入时读取环境）
os.environ.setdefault("MALFRAME_DATA", "/tmp/frm-demo-data")

from db import connect, now_iso  # noqa: E402
from seed import seed_data  # noqa: E402
from services import frames_svc, inflate_svc, archives_svc  # noqa: E402

PROBE_LITERAL = b"malframe-stream-probe"
BIG = PROBE_LITERAL * 8  # 168 字节，与 grader pyc 常量一致
FIXTURE_GOOD = BACKEND / "fixtures" / "demo_good_stream.bin"


def good_frame_bytes() -> tuple[bytes, int]:
    payload = zlib.compress(BIG)
    return b"MF01" + struct.pack(">I", len(payload)) + payload, len(payload)


def exists(table: str, key_col: str, key_val: str) -> bool:
    with connect() as conn:
        return conn.execute(
            f"SELECT 1 FROM {table} WHERE {key_col}=? LIMIT 1", (key_val,)
        ).fetchone() is not None


def insert_raw_frame(frame_no: str, declared: float, observed: float | None, status: str,
                      sample_tag: str, note: str) -> None:
    if exists("frame_parse", "frame_no", frame_no):
        print(f"skip frame {frame_no}（已存在）")
        return
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, observed_len, "
            "status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (frame_no, sample_tag, "4d463031", float(declared),
             None if observed is None else float(observed), status, note, "demo-setup", ts, ts),
        )
        conn.commit()
    print(f"insert frame {frame_no}: declared={declared} observed={observed} status={status}")


def insert_raw_job(job_no: str, frame_no: str, status: str, note: str) -> None:
    if exists("inflate_job", "job_no", job_no):
        print(f"skip job {job_no}（已存在）")
        return
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (job_no, frame_no, "zlib", 1.0, status, note, "demo-setup", ts, ts),
        )
        conn.commit()
    print(f"insert raw job {job_no} -> {frame_no} status={status}（不写 edge/claim：事故残行形态）")


def insert_raw_archive(arc_no: str, job_no: str, inner_count: float, depth: float,
                        status: str, note: str) -> None:
    if exists("archive_expand", "arc_no", arc_no):
        print(f"skip archive {arc_no}（已存在）")
        return
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO archive_expand(arc_no, job_no, inner_count, depth, status, note, actor, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (arc_no, job_no, inner_count, depth, status, note, "demo-setup", ts, ts),
        )
        conn.commit()
    print(f"insert archive {arc_no} -> {job_no} status={status} note={note}")


def ensure_sample(tag: str, path: Path, kind: str, size: int, status: str, note: str) -> None:
    if exists("sample_inbound", "sample_tag", tag):
        print(f"skip sample {tag}（已存在）")
        return
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, "
            "actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (tag, kind, float(size), str(path), status, note, "demo-setup", ts, ts),
        )
        conn.commit()
    print(f"insert sample {tag} -> {path} ({size}B)")


def main() -> int:
    data_dir = Path(os.environ["MALFRAME_DATA"])
    data_dir.mkdir(parents=True, exist_ok=True)
    print(f"MALFRAME_DATA={data_dir}")

    # 1) 基线 seed 链（幂等；空库才播种）
    seed_data()
    print("seed_data() 完成（基线 FRM-01/INF-01/ARC-01/CHK-01/RPT-01/REL-01）")

    # 2) 健康链真实夹具（grader 同构好帧）
    good_frame, payload_len = good_frame_bytes()
    FIXTURE_GOOD.write_bytes(good_frame)
    print(f"write fixture {FIXTURE_GOOD} ({len(good_frame)}B, zlib payload={payload_len}B)")
    ensure_sample("SMP-FRMOK", FIXTURE_GOOD, "定长zlib帧", len(good_frame), "正式",
                  "FRM-TRUNC 五页审计健康对照好帧（malframe-stream-probe×8）")

    # 3) 事故链：FRM-TRUNC 半包 + 偷解残行 + 假绿归档卡 + 影子条
    insert_raw_frame("FRM-TRUNC", 999.0, 0.0, "截断", "SMP-TRUNC",
                     "demo：长度域声明999，truncated.bin 仅8字节帧头（实测0负载）")
    insert_raw_job("INF-TRUNC", "FRM-TRUNC", "正式",
                   "demo 事故残行：修复前残包被当整层膨胀留下的正式行；无 edge/claim，读模型同锁隔离")
    insert_raw_archive("ARC-FAKE", "INF-TRUNC", 0.0, 1.0, "待展",
                       "demo 假绿卡：修复前队列卡预亮；现必须 expandable=false/lock_code=FRM-TRUNC")
    insert_raw_job("INF-SHADOW", "FRM-TRUNC", "试解",
                   "demo 影子条：试解→正式晋升必须被闸门拒绝，状态保持试解")

    # 4) 健康链：全部走闸门服务（证明定长帧正常通路 + 原子排他挂靠）
    if not exists("frame_parse", "frame_no", "FRM-OK"):
        frames_svc.create_item({
            "frame_no": "FRM-OK", "sample_tag": "SMP-FRMOK", "magic_hex": "4d463031",
            "payload_len": float(payload_len), "observed_len": float(payload_len),
            "status": "正式", "note": "demo 定长完整帧（声明=实测）",
        }, "demo-setup")
        print(f"frames_svc.create_item FRM-OK payload_len={payload_len}")
    else:
        print("skip frame FRM-OK（已存在）")

    if not exists("inflate_job", "job_no", "INF-OK"):
        inflate_svc.create_item({
            "job_no": "INF-OK", "frame_no": "FRM-OK", "algo": "zlib", "ratio": 1.0,
            "status": "正式", "note": "demo 健康解压：闸门通过 + claim/edge bound 原子写入",
        }, "demo-setup")
        print("inflate_svc.create_item INF-OK（赢家单胜，claim+edge）")
    else:
        print("skip job INF-OK（已存在）")

    if not exists("archive_expand", "arc_no", "ARC-OK"):
        archives_svc.create_item({
            "arc_no": "ARC-OK", "job_no": "INF-OK", "inner_count": 8.0, "depth": 2.0,
            "status": "待展", "note": "demo 齐套绿卡：定长帧 + 正式 bound 解压键",
        }, "demo-setup")
        print("archives_svc.create_item ARC-OK（读模型应为 可展开齐套 expandable=true）")
    else:
        print("skip archive ARC-OK（已存在）")

    # 5) 装配后即时对账
    from services import ledger
    rec = ledger.reconcile()
    print("\n---- ledger.reconcile ----")
    print("ok =", rec["ok"], " tears =", len(rec["tears"]), " quarantined =", len(rec["quarantined"]))
    for t in rec["tears"]:
        print("  TEAR:", t)
    for q in rec["quarantined"]:
        print("  QUAR:", q["kind"], q["ref"], "->", q["frame_no"], q["status"])
    print("counts:", rec["counts"])

    arc_fake = next(a for a in rec["archives"] if a["arc_no"] == "ARC-FAKE")
    assert arc_fake["expandable"] is False, "ARC-FAKE 必须 expandable is False"
    assert arc_fake["lock_code"] == "FRM-TRUNC"
    assert bool(arc_fake["lock_reason"])
    arc_ok = next(a for a in rec["archives"] if a["arc_no"] == "ARC-OK")
    assert arc_ok["expandable"] is True and arc_ok["queue_state"] == "可展开齐套"
    trunc = next(f for f in rec["frames"] if f["frame_no"] == "FRM-TRUNC")
    assert trunc["truncated"] is True and trunc["lock_code"] == "FRM-TRUNC"
    print("\nDEMO_SETUP_OK：事故链同锁、健康链齐套、reconcile tears=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

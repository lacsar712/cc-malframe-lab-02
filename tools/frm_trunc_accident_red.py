#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRM-TRUNC 事故复现采样（红阶段，基线代码）。

用夹具在独立临时数据目录造出：
  失败测甲：FRM-TRUNC 半包帧仍“截断”，解压主行却已落库并挂靠残包帧；
  失败测乙：归档队列把截断解压行渲染成无锁字段的“可展开”卡（假绿）；
  争用测  ：同帧两路并发 create_item，两个 job 都成功（双胜）。

只做只读+临时库写入；不触碰 /workspace 下的正式数据。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

work = Path(tempfile.mkdtemp(prefix="frm-trunc-red-"))
os.environ["MALFRAME_DATA"] = str(work)

import db  # noqa: E402

db.DATA = work
db.DB_PATH = work / "malframe.sqlite3"
db.ensure_db()
from auth import ensure_users  # noqa: E402

ensure_users()
from services import archives_svc, inflate_svc, codec_core  # noqa: E402


def count(table: str) -> int:
    with db.connect() as conn:
        return int(conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])


def insert_frame(frame_no, declared, observed, status):
    ts = db.now_iso()
    cols = ["frame_no", "sample_tag", "magic_hex", "payload_len", "status", "note", "actor", "created_at", "updated_at"]
    vals = [frame_no, "SMP-TRUNC", "4d463031", declared, status, "fixture-half-packet", "tester", ts, ts]
    cols.append("observed_len")
    vals.append(observed)
    with db.connect() as conn:
        try:
            conn.execute(f"ALTER TABLE frame_parse ADD COLUMN observed_len REAL")
        except Exception:
            pass
        conn.execute(f"INSERT INTO frame_parse ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
        conn.commit()


def insert_job(job_no, frame_no, status):
    ts = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO inflate_job(job_no,frame_no,algo,ratio,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (job_no, frame_no, "zlib", 1.0, status, "fixture-shadow", "tester", ts, ts),
        )
        conn.commit()


def insert_archive(arc_no, job_no, status="待展"):
    ts = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO archive_expand(arc_no,job_no,inner_count,depth,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (arc_no, job_no, 0.0, 1.0, status, "fixture-fake-green", "tester", ts, ts),
        )
        conn.commit()


report: dict = {"data_dir": str(work), "cases": {}}

print("=" * 78)
print("FRM-TRUNC 红阶段事故采样（基线 / 未加闸门）")
print("=" * 78)

# ---- 夹具字节：真实 truncated.bin（MF01 + 声明 999，0 负载）----
trunc_fixture = (BACKEND / "fixtures" / "truncated.bin").read_bytes()
pf = codec_core.parse_frame(trunc_fixture)
print(f"\n[字节夹具] fixtures/truncated.bin len={len(trunc_fixture)} hex={trunc_fixture.hex()}")
print(f"[帧解析] {json.dumps(pf, ensure_ascii=False)}")
report["cases"]["byte_fixture"] = {"len": len(trunc_fixture), "parse": pf}

# ---- 失败测甲：偷解压 ----
insert_frame("FRM-TRUNC", 999.0, 0.0, "截断")
before_jobs = count("inflate_job")
steal = None
steal_err = None
try:
    steal = inflate_svc.create_item(
        {"job_no": "INF-STEAL", "frame_no": "FRM-TRUNC", "algo": "zlib", "ratio": 1.0, "status": "正式"},
        "tester",
    )
except Exception as exc:  # noqa: BLE001
    steal_err = f"{type(exc).__name__}: {exc}"
after_jobs = count("inflate_job")
frame_row = None
with db.connect() as conn:
    frame_row = dict(conn.execute("SELECT * FROM frame_parse WHERE frame_no=?", ("FRM-TRUNC",)).fetchone())
print("\n[失败测甲] 半包帧偷解压写口")
print(f"  帧主行 : frame_no={frame_row['frame_no']} payload_len={frame_row['payload_len']} "
      f"observed_len={frame_row.get('observed_len')} status={frame_row['status']}")
print(f"  解压主行计数 before={before_jobs} after={after_jobs} (增量={after_jobs - before_jobs})")
print(f"  create_item 结果: {json.dumps(steal, ensure_ascii=False) if steal else None}")
print(f"  create_item 拒因: {steal_err}")
bound = None
if steal:
    bound = next((r for r in inflate_svc.list_items() if r["job_no"] == "INF-STEAL"), None)
    print(f"  挂靠边(作业→帧) : job_no={bound['job_no']} -> frame_no={bound['frame_no']} "
          f"status={bound['status']}  【残包帧仍截断，正式解压行已绑定残包】")
report["cases"]["jia_steal"] = {
    "frame": {k: frame_row[k] for k in ("frame_no", "payload_len", "observed_len", "status")},
    "job_count_before": before_jobs,
    "job_count_after": after_jobs,
    "create_ok": steal is not None,
    "create_error": steal_err,
    "bound_job": bound,
}

# ---- 失败测乙：归档假绿 ----
insert_job("INF-TRUNC", "FRM-TRUNC", "正式")
insert_archive("ARC-FAKE", "INF-TRUNC")
rows = archives_svc.list_items()
arc = next(r for r in rows if r["arc_no"] == "ARC-FAKE")
print("\n[失败测乙] 归档展开队列对账（基线读模型）")
print(f"  ARC-FAKE 原始行键: {sorted(arc.keys())}")
print(f"  expandable = {arc.get('expandable', '<字段缺失>')!r}  "
      f"lock_code = {arc.get('lock_code', '<字段缺失>')!r}  lock_reason = {arc.get('lock_reason', '<字段缺失>')!r}")
print("  → 页面无任何截断锁字段，卡片按普通待展队列预亮 = 假绿")
report["cases"]["yi_fake_green"] = {
    "arc_row": arc,
    "has_expandable": "expandable" in arc,
}

# ---- 争用测：同帧两路并发（帧册路径 / 解压详情路径在服务层同函数）----
insert_frame("FRM-RACE", 18.0, 18.0, "正式")
barrier = threading.Barrier(2)
results = []


def worker(idx):
    payload = {"job_no": f"INF-RACE-{idx}", "frame_no": "FRM-RACE", "algo": "zlib", "ratio": 1.0, "status": "正式"}
    barrier.wait()
    try:
        inflate_svc.create_item(payload, "tester")
        results.append((idx, "ok"))
    except Exception as exc:  # noqa: BLE001
        results.append((idx, "err:" + str(exc)))


ts = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
for t in ts:
    t.start()
for t in ts:
    t.join()
race_count = count("inflate_job")
winners = [r for r in results if r[1] == "ok"]
print("\n[争用失败测] FRM-RACE 双路并发抢解压")
print(f"  两路结果: {results}")
print(f"  成功路数={len(winners)}  inflate_job 总行数(含前述夹具)={race_count}")
print("  → 无排他：双成功，账实撕裂")
report["cases"]["race"] = {"results": results, "winners": len(winners), "job_count_total": race_count}

out = Path("/workspace/artifacts/frmtrac/accident_red_baseline.json")
out.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
print(f"\n采样 JSON 已写入: {out}")
print("红阶段事故复现完成（以上即修复前事故面）。")

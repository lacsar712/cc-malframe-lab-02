#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRM-TRUNC 争用 / 对账压测（经 http_core.handle 路由垫片，等价于 HTTP 全链路）。

覆盖任务的争用失败测“打帧册与解压详情两路并发”：
  每一轮为一条全新定长帧，用 Barrier 让两个线程同时打
    路径甲 POST /api/frames/decompress （帧列表“点开解压写口”）
    路径乙 POST /api/inflate/run       （解压详情写口）
  两路使用不同 job_no；期望恰好一路 2xx 单胜，另一路 400/409（FRAME-CLAIM/闸门），
  且 inflate_job / frame_claim / inflate_edge 各只多一条。

加厚压测：每条帧 4 路并发（两路 URL 混合）× 多帧。
收口对账：GET /api/ledger/reconcile —— tears 必须为 0；
另造 FRM-TRUNC 事故夹具链（裸影子正式作业 + 假绿归档卡），验证：
  偷解压 API 整笔拒绝、影子晋升拒绝、归档卡 expandable is False 且 lock_code=FRM-TRUNC。

产物：artifacts/frmtrac/contention_stress.json + .md；任何单胜破坏/账实撕裂 → 退出码 1。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]
BACKEND = WORKSPACE / "backend"
OUT_DIR = WORKSPACE / "artifacts" / "frmtrac"
OUT_DIR.mkdir(parents=True, exist_ok=True)

DATA_DIR = Path(tempfile.mkdtemp(prefix="frm-trunc-stress-"))
os.environ["MALFRAME_DATA"] = str(DATA_DIR)
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import http_core  # noqa: E402

http_core.boot()


def call(method: str, path: str, body: dict | None = None, token: str = ""):
    headers = {"X-Malframe-Token": token} if token else {}
    st, b, ct, _set_c, _del_c, _redir = http_core.handle(method, path, body or {}, {}, headers)
    try:
        data = json.loads(b.decode("utf-8"))
    except Exception:
        data = {"_raw": b.decode("utf-8", "replace")}
    return st, data


# 登录 admin（dispatcher 写权限）
st, login = call("POST", "/api/login", {"username": "admin", "password": "admin123"})
TOKEN = login.get("token", "")
assert st == 200 and TOKEN, f"登录失败: {st} {login}"
print(f"[boot] 临时数据目录 {DATA_DIR}；admin 登录 token={TOKEN[:8]}…")


def db_count(table: str) -> int:
    with db.connect() as conn:
        return int(conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])


def raw_insert_trunc_chain() -> None:
    """复刻 grader 失败测乙/丁的事故夹具（基线遗留的裸行，修复后应被读模型同锁）。"""
    ts = db.now_iso()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO frame_parse(frame_no,sample_tag,magic_hex,payload_len,observed_len,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("FRM-TRUNC", "SMP-TRUNC", "4d463031", 999.0, 0.0, "截断", "fixture-half-packet", "tester", ts, ts),
        )
        conn.execute(
            "INSERT INTO inflate_job(job_no,frame_no,algo,ratio,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("INF-TRUNC", "FRM-TRUNC", "zlib", 1.0, "正式", "fixture-shadow", "tester", ts, ts),
        )
        conn.execute(
            "INSERT INTO archive_expand(arc_no,job_no,inner_count,depth,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("ARC-FAKE", "INF-TRUNC", 0.0, 1.0, "待展", "fixture-fake-green", "tester", ts, ts),
        )
        conn.execute(
            "INSERT INTO inflate_job(job_no,frame_no,algo,ratio,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("INF-SHADOW", "FRM-TRUNC", "zlib", 1.0, "试解", "fixture-shadow", "tester", ts, ts),
        )
        conn.commit()


raw_insert_trunc_chain()
print("[fixture] 已植入 FRM-TRUNC 事故链：FRM-TRUNC(999/0/截断) + INF-TRUNC(裸正式) + ARC-FAKE + INF-SHADOW(试解)")

# ---- 事故面经 HTTP 垫片复验（修复后必须全部被拒/被锁）----
guard_checks = []
st, steal = call("POST", "/api/frames/decompress",
                 {"frame_no": "FRM-TRUNC", "job_no": "INF-STEAL-HTTP"}, TOKEN)
guard_checks.append({
    "check": "截断帧经帧册路径偷解压 → 整笔拒绝",
    "http_status": st, "ok": st == 400 and "FRM-TRUNC" in str(steal.get("error")) and "截断" in str(steal.get("error")),
    "response": steal,
})
st2, steal2 = call("POST", "/api/inflate/run",
                   {"frame_no": "FRM-TRUNC", "job_no": "INF-STEAL-HTTP2"}, TOKEN)
guard_checks.append({
    "check": "截断帧经解压详情路径偷解压 → 整笔拒绝",
    "http_status": st2, "ok": st2 == 400 and "FRM-TRUNC" in str(steal2.get("error")),
    "response": steal2,
})
shadow_id = None
with db.connect() as conn:
    r = conn.execute("SELECT id FROM inflate_job WHERE job_no='INF-SHADOW'").fetchone()
    shadow_id = int(r["id"])
st3, promo = call("POST", f"/api/inflate/{shadow_id}/status", {"status": "正式"}, TOKEN)
guard_checks.append({
    "check": "截断帧影子条 INF-SHADOW 晋升正式 → 拒绝且状态不变",
    "http_status": st3, "ok": st3 == 400 and ("FRM-TRUNC" in str(promo.get("error")) or "截断" in str(promo.get("error"))),
    "response": promo,
})
with db.connect() as conn:
    shadow_status = conn.execute("SELECT status FROM inflate_job WHERE job_no='INF-SHADOW'").fetchone()["status"]
guard_checks[-1]["status_after"] = shadow_status
guard_checks[-1]["ok"] = guard_checks[-1]["ok"] and shadow_status == "试解"

st4, card = call("POST", "/api/archives/expand-card", {"arc_no": "ARC-FAKE"}, TOKEN)
fc = card.get("card", {})
guard_checks.append({
    "check": "归档卡 ARC-FAKE 对账 → expandable is False / lock_code=FRM-TRUNC / 有拒因",
    "http_status": st4,
    "ok": st4 == 200 and fc.get("expandable") is False and fc.get("lock_code") == "FRM-TRUNC" and bool(fc.get("lock_reason")),
    "card": {k: fc.get(k) for k in ("expandable", "queue_state", "lock_code", "lock_reason", "frame_truncated")},
})

# 只读账号不得写
st_obs, login_obs = call("POST", "/api/login", {"username": "observer", "password": "admin123"})
OBS_TOKEN = login_obs.get("token", "")
st_obs_write, obs_resp = call("POST", "/api/frames/decompress",
                              {"frame_no": "FRM-TRUNC", "job_no": "INF-OBS"}, OBS_TOKEN)
guard_checks.append({
    "check": "observer 只读账号写口 → 403",
    "http_status": st_obs_write, "ok": st_obs_write == 403, "response": obs_resp,
})
print(f"[guard] 事故面闸门复验 {sum(1 for g in guard_checks if g['ok'])}/{len(guard_checks)} 通过")

# ---- 两路并发争用压测 ----
rounds: list[dict] = []


def one_cross_path_round(round_idx: int) -> dict:
    st_p, prov = call("POST", "/api/ledger/race-frame", {"prefix": f"FRM-X{round_idx:02d}"}, TOKEN)
    frame_no = prov.get("frame_no")
    assert st_p == 200 and frame_no, prov
    barrier = threading.Barrier(2)
    results: list[dict] = []

    def hit(route: str, path: str, job_no: str):
        barrier.wait()
        s, data = call("POST", path, {"frame_no": frame_no, "job_no": job_no}, TOKEN)
        results.append({"route": route, "http_status": s,
                       "ok": 200 <= s < 300,
                       "job_no": job_no,
                       "error": data.get("error"), "lock_code": data.get("lock_code"),
                       "created_job": (data.get("item") or {}).get("job_no")})

    t1 = threading.Thread(target=hit, args=("frame-book", "/api/frames/decompress", f"INF-X{round_idx:02d}-F"))
    t2 = threading.Thread(target=hit, args=("inflate-detail", "/api/inflate/run", f"INF-X{round_idx:02d}-I"))
    t1.start(); t2.start(); t1.join(); t2.join()
    winners = [r for r in results if r["ok"]]
    with db.connect() as conn:
        jobs = conn.execute("SELECT COUNT(*) AS c FROM inflate_job WHERE frame_no=?", (frame_no,)).fetchone()["c"]
        claims = conn.execute("SELECT COUNT(*) AS c FROM frame_claim WHERE frame_no=?", (frame_no,)).fetchone()["c"]
        edges = conn.execute("SELECT COUNT(*) AS c FROM inflate_edge WHERE frame_no=?", (frame_no,)).fetchone()["c"]
        edge_states = [dict(r) for r in conn.execute(
            "SELECT job_no, edge_state, edge_torn FROM inflate_edge WHERE frame_no=?", (frame_no,)).fetchall()]
    row = {
        "round": round_idx, "frame_no": frame_no, "results": results,
        "winners": len(winners), "inflate_jobs_for_frame": int(jobs),
        "claims": int(claims), "edges": int(edges), "edge_states": edge_states,
        "single_winner": len(winners) == 1 and int(jobs) == 1 and int(claims) == 1 and int(edges) == 1,
    }
    rounds.append(row)
    return row


for i in range(1, 11):
    r = one_cross_path_round(i)
    print(f"[race] 轮次{i:02d} {r['frame_no']}: winners={r['winners']} jobs={r['inflate_jobs_for_frame']} "
          f"claims={r['claims']} edges={r['edges']} -> {'单胜OK' if r['single_winner'] else '撕裂!!'}")

# ---- 4 路并发加厚：每帧 4 个请求混合两路 URL ----
multi_rounds = []
for mi in range(1, 6):
    st_p, prov = call("POST", "/api/ledger/race-frame", {"prefix": f"FRM-M{mi:02d}"}, TOKEN)
    frame_no = prov["frame_no"]
    barrier = threading.Barrier(4)
    results: list[dict] = []

    def hit4(k: int):
        path = "/api/frames/decompress" if k % 2 == 0 else "/api/inflate/run"
        route = "frame-book" if k % 2 == 0 else "inflate-detail"
        barrier.wait()
        s, data = call("POST", path, {"frame_no": frame_no, "job_no": f"INF-M{mi:02d}-{k}"}, TOKEN)
        results.append({"k": k, "route": route, "http_status": s, "ok": 200 <= s < 300,
                        "lock_code": data.get("lock_code"), "error": data.get("error")})

    ts = [threading.Thread(target=hit4, args=(k,)) for k in range(4)]
    for t in ts: t.start()
    for t in ts: t.join()
    winners = [r for r in results if r["ok"]]
    with db.connect() as conn:
        jobs = conn.execute("SELECT COUNT(*) AS c FROM inflate_job WHERE frame_no=?", (frame_no,)).fetchone()["c"]
        claims = conn.execute("SELECT COUNT(*) AS c FROM frame_claim WHERE frame_no=?", (frame_no,)).fetchone()["c"]
        edges = conn.execute("SELECT COUNT(*) AS c FROM inflate_edge WHERE frame_no=?", (frame_no,)).fetchone()["c"]
    row = {"frame": frame_no, "results": results, "winners": len(winners),
           "jobs": int(jobs), "claims": int(claims), "edges": int(edges),
           "single_winner": len(winners) == 1 and int(jobs) == 1 and int(claims) == 1 and int(edges) == 1}
    multi_rounds.append(row)
    print(f"[stress4] {frame_no}: 4路并发 winners={row['winners']} jobs={row['jobs']} "
          f"claims={row['claims']} edges={row['edges']} -> {'单胜OK' if row['single_winner'] else '撕裂!!'}")

# ---- 全量对账 + 看板 + 重放采样（经 GET 路由）----
st_rec, rec = call("GET", "/api/ledger/reconcile", token=TOKEN)
st_board, board = call("GET", "/api/ledger/board", token=TOKEN)
st_rep, rep = call("GET", "/api/ledger/replay-samples", token=TOKEN)
st_joint, joint = call("GET", "/api/ledger/joint?frame_no=" + rounds[0]["frame_no"], token=TOKEN)

totals = {
    "inflate_job": db_count("inflate_job"),
    "inflate_edge": db_count("inflate_edge"),
    "frame_claim": db_count("frame_claim"),
    "frame_parse": db_count("frame_parse"),
    "archive_expand": db_count("archive_expand"),
}
print(f"[reconcile] http={st_rec} ok={rec.get('ok')} counts={json.dumps(rec.get('counts'), ensure_ascii=False)}")
print(f"[replay] http={st_rep} all_equivalent={rep.get('all_equivalent')} sweep_all_match={rep.get('sweep_all_match')}")
print(f"[joint] http={st_joint} rows={len(joint.get('joint') or [])}")
print(f"[tables] {totals}")

race_ok = all(r["single_winner"] for r in rounds) and all(r["single_winner"] for r in multi_rounds)
guard_ok = all(g["ok"] for g in guard_checks)
recon_ok = st_rec == 200 and rec.get("ok") is True and len(rec.get("tears", [])) == 0
replay_ok = st_rep == 200 and rep.get("all_equivalent") is True
joint_ok = st_joint == 200 and bool(joint.get("joint")) and joint["joint"][-1].get("edge_state") == "bound" \
    and joint["joint"][-1].get("edge_torn") is False

overall = race_ok and guard_ok and recon_ok and replay_ok and joint_ok

payload = {
    "label": "FRM-TRUNC 两路并发争用与对账压测",
    "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    "harness": "tools/frm_trunc_contention.py -> http_core.handle (threads, Barrier)",
    "data_dir": str(DATA_DIR),
    "guard_checks": guard_checks,
    "cross_path_rounds": rounds,
    "four_way_rounds": multi_rounds,
    "reconcile_counts": rec.get("counts"),
    "reconcile_tears": rec.get("tears"),
    "reconcile_quarantined": rec.get("quarantined"),
    "replay_summary": {"all_equivalent": rep.get("all_equivalent"),
                       "case_count": rep.get("case_count"),
                       "sweep_all_match": rep.get("sweep_all_match")},
    "joint_sample": joint.get("joint", [{}])[-1] if joint.get("joint") else None,
    "table_counts": totals,
    "verdicts": {"guard_ok": guard_ok, "race_single_winner": race_ok,
                 "reconcile_no_tears": recon_ok, "replay_equivalent": replay_ok,
                 "joint_bound": joint_ok, "overall": bool(overall)},
}
(OUT_DIR / "contention_stress.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

# Markdown 报告
md = []
md.append("# FRM-TRUNC 争用与对账压测报告\n")
md.append(f"- 时间：{payload['generated_at']}")
md.append(f"- 压测栈：`http_core.handle` 路由垫片 + 线程 + `threading.Barrier`（与 Waitress 8 线程同模型）")
md.append(f"- 临时库：`{DATA_DIR}`\n")
md.append("## 1. 事故面闸门复验（修复后）\n")
md.append("| 检查 | HTTP | 结果 |")
md.append("|---|---:|---|")
for g in guard_checks:
    md.append(f"| {g['check']} | {g['http_status']} | {'✅ 通过' if g['ok'] else '❌ 失败'} |")
md.append("\n## 2. 帧册路径 × 解压详情路径 两路并发（10 轮，每轮全新定长帧）\n")
md.append("| 轮次 | 帧号 | 帧册路径 | 解压详情路径 | 胜路数 | job/claim/edge | 结论 |")
md.append("|---:|---|---|---|---:|---|---|")
for r in rounds:
    by_route = {x["route"]: x for x in r["results"]}
    def cell(route):
        x = by_route.get(route, {})
        return f"{x.get('http_status')}/{'胜' if x.get('ok') else '拒' + (':' + str(x.get('lock_code')) if x.get('lock_code') else '')}"
    md.append(f"| {r['round']} | `{r['frame_no']}` | {cell('frame-book')} | {cell('inflate-detail')} | "
              f"{r['winners']} | {r['inflate_jobs_for_frame']}/{r['claims']}/{r['edges']} | "
              f"{'✅ 单胜' if r['single_winner'] else '❌ 撕裂'} |")
md.append("\n## 3. 四路并发加厚（5 帧 × 4 线程，两路 URL 混合）\n")
md.append("| 帧号 | 各路状态 | 胜路数 | job/claim/edge | 结论 |")
md.append("|---|---|---:|---|---|")
for r in multi_rounds:
    cells = " ".join(f"#{x['k']}={x['http_status']}{'胜' if x['ok'] else '拒'}" for x in r["results"])
    md.append(f"| `{r['frame']}` | {cells} | {r['winners']} | {r['jobs']}/{r['claims']}/{r['edges']} | "
              f"{'✅ 单胜' if r['single_winner'] else '❌ 撕裂'} |")
md.append("\n## 4. 账实对账\n")
md.append(f"- reconcile.ok = `{rec.get('ok')}`；tears = {len(rec.get('tears', []))}（硬撕裂必须 0）")
md.append(f"- counts：`{json.dumps(rec.get('counts'), ensure_ascii=False)}`")
md.append(f"- 隔离项（截断帧上的原始影子行，只锁不删）：{len(rec.get('quarantined', []))} 条")
for q in rec.get("quarantined", []):
    md.append(f"  - `{q['kind']}` {q['ref']}：{q['detail']}")
md.append(f"- 重放采样 all_equivalent = `{rep.get('all_equivalent')}`，split 扫掠全匹配 = `{rep.get('sweep_all_match')}`")
jlast = (joint.get("joint") or [{}])[-1]
md.append(f"- 联查末行：edge_job_no=`{jlast.get('edge_job_no')}` edge_state=`{jlast.get('edge_state')}` "
          f"edge_torn=`{jlast.get('edge_torn')}`\n")
md.append("## 5. 总结论\n")
for k, v in payload["verdicts"].items():
    md.append(f"- {k}: **{'✅' if v else '❌'}**")
md.append(f"\n**OVERALL = {'PASS' if overall else 'FAIL'}**")
(OUT_DIR / "contention_stress.md").write_text("\n".join(md) + "\n", encoding="utf-8")

print("\n" + "=" * 84)
print(f"race_ok={race_ok} guard_ok={guard_ok} recon_ok={recon_ok} replay_ok={replay_ok} joint_ok={joint_ok}")
print(f"产物: {OUT_DIR / 'contention_stress.json'} / .md")
print(f"OVERALL={'PASS' if overall else 'FAIL'}")
raise SystemExit(0 if overall else 1)

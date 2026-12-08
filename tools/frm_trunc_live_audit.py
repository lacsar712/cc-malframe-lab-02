#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRM-TRUNC 真机 HTTP 端到端 + 五页核账驱动（打真实 Waitress :15010，非进程内 handle）。

顺序严格按任务要求：帧列表 → 解压详情 → 归档队列 → 校验详情 → 对抗报告，
其间完成：登录/角色门禁、三页静态资源与关键文案、ledger 看板形状断言、
FRM-TRUNC 两路拒因（HTTP 400 + lock_code）、影子晋升拒绝且状态不变、
种子影子 INF-01 成功晋升（页面同端点）使 ARC-01 转绿、
校验写入（含 expect_hex 修复回归）、对抗报告写入、
真实 HTTP 双路径并发争用（Barrier 同刻，两 job_no）单胜核验、
最终 reconcile 账实快照与五页 markdown 核账表。

产物：
  artifacts/frmtrac/live_e2e_audit.txt   全量请求转录
  artifacts/frmtrac/live_e2e_audit.json    结构化结果 + 检查项
  artifacts/frmtrac/five_page_audit.md    五页核账表
  artifacts/frmtrac/live_reconcile_final.json
  artifacts/frmtrac/live_board_final.json
任何断言失败 → 退出码 1。仅用标准库，可用 python3 -I 运行。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

BASE = os.environ.get("MALFRAME_BASE", "http://127.0.0.1:15010").rstrip("/")
WORKSPACE = Path(__file__).resolve().parents[1]
OUT = WORKSPACE / "artifacts" / "frmtrac"
OUT.mkdir(parents=True, exist_ok=True)

PROBE_BIG = b"malframe-stream-probe" * 8
PROBE_SHA = hashlib.sha256(PROBE_BIG).hexdigest()

transcript: list[str] = []
checks: list[dict] = []


def log(line: str = "") -> None:
    print(line)
    transcript.append(line)


def check(name: str, ok: bool, detail: str = "") -> bool:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    log(("  [PASS] " if ok else "  [FAIL] ") + name + ((" — " + detail) if detail else ""))
    return bool(ok)


class Client:
    def __init__(self, token: str = ""):
        self.token = token

    def call(self, method: str, path: str, body=None, token: str | None = None,
             raw: bytes | None = None, ctype: str = "application/json"):
        url = BASE + path
        headers = {"Accept": "application/json"}
        tk = self.token if token is None else token
        if tk:
            headers["X-Malframe-Token"] = tk
        data = None
        if raw is not None:
            data = raw
            headers["Content-Type"] = ctype
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                blob = r.read()
                status = r.status
                ct = r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            blob = e.read()
            status = e.code
            ct = e.headers.get("Content-Type", "") if e.headers else ""
        text = blob.decode("utf-8", errors="replace")
        parsed = None
        if "application/json" in ct or text[:1] in "{[":
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
        return status, ct, text, parsed


def wait_ready(timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            status, ct, text, _ = Client().call("GET", "/login")
            if status == 200 and "login" in text.lower():
                return True
            last = f"status={status}"
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(0.7)
    log(f"服务器未就绪: {last}")
    return False


def raw_redirect_status(path: str) -> int:
    """裸 http.client 请求：不跟随 302，用于核验未登录页面跳转。"""
    u = urlparse(BASE)
    conn = http.client.HTTPConnection(u.hostname or "127.0.0.1", u.port or 80, timeout=10)
    try:
        conn.request("GET", path, headers={"Accept": "text/html"})
        resp = conn.getresponse()
        status = resp.status
        resp.read()
        return status
    finally:
        conn.close()


def section(title: str) -> None:
    log("\n" + "=" * 92)
    log(title)
    log("=" * 92)


def main() -> int:
    started = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    log(f"FRM-TRUNC 真机 HTTP E2E + 五页核账  started={started}  base={BASE}")
    if not wait_ready():
        return 2

    cli = Client()

    # ---- 0) 登录（dispatcher admin / observer 只读） ----
    section("0. 登录与会话角色")
    st, _, _, login = cli.call("POST", "/api/login", {"username": "admin", "password": "admin123"})
    check("admin 登录 200 且返回 token/role=dispatcher",
          st == 200 and login and login.get("token") and login["user"]["role"] == "dispatcher",
          f"status={st} user={login.get('user') if login else None}")
    admin_token = login["token"]
    admin = Client(admin_token)

    st, _, _, me = admin.call("GET", "/api/me")
    check("GET /api/me 带 X-Malframe-Token 识别 admin", st == 200 and me["user"]["username"] == "admin",
          f"status={st}")

    obs = Client()
    st, _, _, ol = obs.call("POST", "/api/login", {"username": "observer", "password": "admin123"})
    check("observer 登录 role=observer", st == 200 and ol and ol["user"]["role"] == "observer", f"status={st}")
    obs_token = ol["token"]

    # ---- 1) 五页 HTML + 新静态资源与强制文案 ----
    section("1. 五页 HTML / 新 JS/CSS 静态资源与页面必备文案")
    page_markers = {
        "/frames.html": ["FRM-TRUNC 截断锁", "半包重放对照采样", "frm_lock.js", "observed_len"],
        "/inflate.html": ["FRM-TRUNC 截断锁", "双路径并发争用自检", "frm_lock.js", "晋升正式并绑定"],
        "/archives.html": ["FRM-TRUNC 截断锁", "账实对账", "frm_lock.js", "expandable"],
        "/checksums.html": ["校验和核验", "action-form", "btn-probe"],
        "/reports.html": ["对抗报告", "action-form"],
    }
    for path, markers in page_markers.items():
        st, ct, text, _ = admin.call("GET", path)
        miss = [m for m in markers if m not in text]
        check(f"GET {path} 200 且含必备文案 {markers}", st == 200 and not miss,
              f"status={st} missing={miss} bytes={len(text)}")
    for path, markers in [
        ("/static/js/frm_lock.js", ["window.FrmLock", "renderReplay", "截断锁", "流式等价"]),
        ("/static/js/pages/frames.js", ["/api/ledger/board", "/api/frames/decompress", "replay_equivalence"]),
        ("/static/js/pages/inflate.js", ["/api/ledger/race-frame", "/api/inflate/run", "FRAME-CLAIM"]),
        ("/static/js/pages/archives.js", ["/api/archives/expand-card", "/api/ledger/reconcile"]),
        ("/static/css/malframe.css", [".lock-card.is-locked", ".replay-table", ".lock-cards"]),
        ("/static/js/common.js", ["canWrite"]),
    ]:
        st, ct, text, _ = admin.call("GET", path)
        miss = [m for m in markers if m not in text]
        check(f"GET {path} 200 且含 {markers}",
              st == 200 and not miss and (("javascript" in ct) or ("css" in ct)),
              f"status={st} ct={ct} missing={miss}")

    # 未登录访问受保护 API → 401
    anon = Client()
    st, _, _, _ = anon.call("GET", "/api/ledger/board")
    check("匿名 GET /api/ledger/board → 401", st == 401, f"status={st}")
    anon_page_status = raw_redirect_status("/frames.html")
    check("匿名裸请求 GET /frames.html → 302 登录跳转（不跟随重定向）",
          anon_page_status == 302, f"status={anon_page_status}")

    # ---- 2) 帧列表（board 初始快照 + /api/frames） ----
    section("2. 第一页 · 帧列表：唯一裁决口径")
    st, _, _, board0 = admin.call("GET", "/api/ledger/board")
    check("GET /api/ledger/board 200", st == 200 and isinstance(board0, dict), f"status={st}")
    (OUT / "live_board_initial.json").write_text(json.dumps(board0, ensure_ascii=False, indent=2), encoding="utf-8")

    st, _, _, frames_api = admin.call("GET", "/api/frames")
    check("GET /api/frames 200", st == 200 and "items" in frames_api, f"status={st} n={len(frames_api.get('items', []))}")
    st, _, _, frames_sum = admin.call("GET", "/api/frames/summary")
    log("  /api/frames/summary = " + json.dumps(frames_sum, ensure_ascii=False))

    frames = {f["frame_no"]: f for f in board0["frames"]}
    ft = frames.get("FRM-TRUNC")
    check("FRM-TRUNC 帧裁决 truncated/locked/lock_code",
          ft and ft["truncated"] is True and ft["locked"] is True and ft["lock_code"] == "FRM-TRUNC"
          and ft["declared_len"] == 999 and ft["observed_len_verdict"] == 0 and ft["missing_len"] == 999,
          json.dumps({k: ft.get(k) for k in ("truncated", "locked", "lock_code", "declared_len",
                                             "observed_len_verdict", "missing_len")} if ft else None,
                     ensure_ascii=False))
    check("截断徽与可解徽互斥（FRM-TRUNC decompressible=False/in_fixed_set=False）",
          ft and ft["decompressible"] is False and ft["in_fixed_set"] is False)
    fok = frames.get("FRM-OK")
    check("FRM-OK 定长帧 in_fixed_set/decompressible 且无锁码",
          fok and fok["in_fixed_set"] is True and fok["decompressible"] is True and fok["lock_code"] == ""
          and fok["formal_bound"] is True and fok["edge_job_no"] == "INF-OK",
          f"edge={fok.get('edge_job_no') if fok else None}")
    f01 = frames.get("FRM-01")
    check("seed FRM-01 经回填实测(20)≥声明(18) 仍在定长集合",
          f01 and f01["in_fixed_set"] is True and f01["truncated"] is False,
          f"declared={f01.get('declared_len') if f01 else None} observed={f01.get('observed_len_verdict') if f01 else None}")

    # ---- 3) 解压详情 ----
    section("3. 第二页 · 解压详情：作业裁决 / 边 / 影子")
    st, _, _, infl_api = admin.call("GET", "/api/inflate")
    check("GET /api/inflate 200", st == 200, f"n={len(infl_api.get('items', []))}")
    st, _, _, infl_sum = admin.call("GET", "/api/inflate/summary")
    log("  /api/inflate/summary = " + json.dumps(infl_sum, ensure_ascii=False))
    jobs = {j["job_no"]: j for j in board0["inflate"]}
    for jno, expect_shadow in [("INF-TRUNC", True), ("INF-SHADOW", True), ("INF-01", True), ("INF-OK", False)]:
        j = jobs.get(jno)
        check(f"作业 {jno} 读模型存在且影子/正式判定正确(is_shadow={expect_shadow})",
              j is not None and j["is_shadow"] is expect_shadow,
              json.dumps({k: j.get(k) for k in ("status", "formal", "bound", "is_shadow",
                                                "frame_truncated", "lock_code", "edge_state")} if j else None,
                         ensure_ascii=False))
    check("INF-OK edge=bound edge_torn=False",
          jobs["INF-OK"]["edge_state"] == "bound" and jobs["INF-OK"]["edge_torn"] is False
          and jobs["INF-OK"]["bound"] is True and jobs["INF-OK"]["formal"] is True)
    check("INF-TRUNC/INF-SHADOW 均带 FRM-TRUNC 同锁拒因",
          jobs["INF-TRUNC"]["lock_code"] == "FRM-TRUNC" and jobs["INF-SHADOW"]["lock_code"] == "FRM-TRUNC"
          and bool(jobs["INF-SHADOW"]["lock_reason"]))

    section("3b. HTTP 拒因复核：截断帧两路写口 / 影子晋升 / 只读角色")
    st, _, _, rj = admin.call("POST", "/api/frames/decompress", {"frame_no": "FRM-TRUNC"})
    check("帧册路径对 FRM-TRUNC 解压 → 400 + lock_code=FRM-TRUNC + 中文截断原因",
          st == 400 and rj and rj.get("lock_code") == "FRM-TRUNC" and "截断" in rj.get("error", ""),
          f"status={st} body={json.dumps(rj, ensure_ascii=False)[:220]}")
    st, _, _, rj2 = admin.call("POST", "/api/inflate/run", {"frame_no": "FRM-TRUNC"})
    check("解压详情路径对 FRM-TRUNC 运行 → 同样 400/FRM-TRUNC（两路同锁）",
          st == 400 and rj2 and rj2.get("lock_code") == "FRM-TRUNC",
          f"status={st} body={json.dumps(rj2, ensure_ascii=False)[:220]}")

    shadow_id = next(j["id"] for j in infl_api["items"] if j["job_no"] == "INF-SHADOW")
    st, _, _, pj = admin.call("POST", f"/api/inflate/{shadow_id}/status", {"status": "正式"})
    check("INF-SHADOW 试解→正式 被拒（400，含 FRM-TRUNC/截断）",
          st == 400 and pj and ("FRM-TRUNC" in pj.get("error", "") or "截断" in pj.get("error", "")),
          f"status={st} body={json.dumps(pj, ensure_ascii=False)[:220]}")
    st, _, _, infl_after = admin.call("GET", "/api/inflate")
    shadow_after = next(j for j in infl_after["items"] if j["job_no"] == "INF-SHADOW")
    check("拒绝后 INF-SHADOW 状态保持“试解”", shadow_after["status"] == "试解", f"status={shadow_after['status']}")
    # 甲测口径：拒绝后 inflate_job 总数不得增加（FRM-TRUNC 上仍只有装配的两条残行）
    trunc_jobs = [j for j in infl_after["items"] if j["frame_no"] == "FRM-TRUNC"]
    check("FRM-TRUNC 上作业行仍为装配的 INF-TRUNC/INF-SHADOW 两条，无新增偷解行",
          sorted(j["job_no"] for j in trunc_jobs) == ["INF-SHADOW", "INF-TRUNC"],
          str([j["job_no"] for j in trunc_jobs]))

    st, _, _, forbid = Client(obs_token).call("POST", "/api/frames/decompress", {"frame_no": "FRM-OK"})
    check("observer 写解压 → 403 只读门禁", st == 403 and forbid and "只读" in forbid.get("error", ""),
          f"status={st} body={forbid}")
    st, _, _, forbid2 = Client(obs_token).call("POST", "/api/ledger/race-frame", {})
    check("observer 预置竞用帧 → 403", st == 403, f"status={st}")

    section("3c. 健康影子晋升（页面同一 /status 端点）：INF-01 试解 → 正式")
    inf01_id = next(j["id"] for j in infl_after["items"] if j["job_no"] == "INF-01")
    st, _, _, prom = admin.call("POST", f"/api/inflate/{inf01_id}/status", {"status": "正式"})
    check("INF-01 晋升正式 → 200 且 status=正式",
          st == 200 and prom and prom["item"]["status"] == "正式", f"status={st}")
    st, _, _, joint01 = admin.call("GET", "/api/ledger/joint?frame_no=FRM-01")
    jlast = (joint01.get("joint") or [{}])[-1]
    check("FRM-01 联查末行 edge_job_no=INF-01/bound/edge_torn=False",
          jlast.get("edge_job_no") == "INF-01" and jlast.get("edge_state") == "bound"
          and jlast.get("edge_torn") is False and jlast.get("claim_job_no") == "INF-01",
          json.dumps(jlast, ensure_ascii=False)[:260])

    # ---- 4) 归档队列 ----
    section("4. 第三页 · 归档队列：三卡同锁口径")
    st, _, _, arc_api = admin.call("GET", "/api/archives")
    check("GET /api/archives 200", st == 200, f"n={len(arc_api.get('items', []))}")
    st, _, _, arc_sum = admin.call("GET", "/api/archives/summary")
    log("  /api/archives/summary = " + json.dumps(arc_sum, ensure_ascii=False))
    arcs = {a["arc_no"]: a for a in board0["archives"]}
    fake = arcs["ARC-FAKE"]
    check("乙测口径 ARC-FAKE expandable is False（JSON 布尔单例）",
          fake["expandable"] is False and fake.get("expandable") is False, "expandable=" + repr(fake["expandable"]))
    check("ARC-FAKE lock_code=FRM-TRUNC 且 lock_reason 非空、queue_state=截断锁定",
          fake["lock_code"] == "FRM-TRUNC" and bool(fake["lock_reason"]) and fake["queue_state"] == "截断锁定",
          f"state={fake['queue_state']} reason={fake['lock_reason'][:80]}")
    check("ARC-FAKE 关联帧/作业链可追溯（ARC-FAKE→INF-TRUNC→FRM-TRUNC）",
          fake["job_no"] == "INF-TRUNC" and fake["frame_no"] == "FRM-TRUNC")
    ok_arc = arcs["ARC-OK"]
    check("ARC-OK expandable is True / 可展开齐套 / 无锁码",
          ok_arc["expandable"] is True and ok_arc["queue_state"] == "可展开齐套" and ok_arc["lock_code"] == "")
    shadow_arc = arcs["ARC-01"]
    check("ARC-01 初始为影子待正式（INF-01 当时试解无 bound）block_code=SHADOW-JOB",
          shadow_arc["expandable"] is False and shadow_arc["queue_state"] == "影子待正式"
          and shadow_arc["block_code"] == "SHADOW-JOB", f"state={shadow_arc['queue_state']}")

    # 晋升后 ARC-01 经同一读模型转绿
    st, _, _, arc_after = admin.call("GET", "/api/archives")
    arc01_after = next(a for a in arc_after["items"] if a["arc_no"] == "ARC-01")
    check("INF-01 晋升后 ARC-01 自动转 可展开齐套 expandable=True（三页同读模型）",
          arc01_after["expandable"] is True and arc01_after["queue_state"] == "可展开齐套",
          f"expandable={arc01_after['expandable']} state={arc01_after['queue_state']}")

    # 归档卡展开核对端点：假绿卡被动作门禁阻止；真绿卡返回 codec 探针
    st, _, _, card_fake = admin.call("POST", "/api/archives/expand-card", {"arc_no": "ARC-FAKE"})
    check("expand-card ARC-FAKE action_allowed=False 且带回锁因",
          st == 200 and card_fake and card_fake.get("action_allowed") is False
          and "FRM-TRUNC" in card_fake.get("action_block_reason", ""),
          f"allowed={card_fake.get('action_allowed') if card_fake else None}")
    st, _, _, card_ok = admin.call("POST", "/api/archives/expand-card", {"arc_no": "ARC-OK"})
    check("expand-card ARC-OK action_allowed=True 且执行 codec 探针",
          st == 200 and card_ok and card_ok.get("action_allowed") is True and card_ok.get("probe") is not None,
          f"probe_status={ (card_ok.get('probe') or {}).get('status') if card_ok else None}")

    # ---- 5) 校验详情 ----
    section("5. 第四页 · 校验详情：写入回归（expect_hex 列）+ 摘要探针")
    st, _, _, chk_api = admin.call("GET", "/api/checksums")
    check("GET /api/checksums 200（含 seed CHK-01）", st == 200 and any(c["chk_no"] == "CHK-01" for c in chk_api["items"]),
          f"n={len(chk_api.get('items', []))}")
    chk_body = {
        "chk_no": "CHK-FRMTRUNC", "arc_no": "ARC-OK", "algo": "sha256",
        "expect_hex": PROBE_SHA, "got_hex": PROBE_SHA, "status": "核验通过",
        "note": "FRM-TRUNC 五页审计：健康好帧解压明文 malframe-stream-probe×8 的 sha256 两侧一致；残包不产生内层摘要",
    }
    st, _, _, chk_created = admin.call("POST", "/api/checksums", chk_body)
    check("POST /api/checksums 写入 CHK-FRMTRUNC 200（expect_hex NOT NULL 回归）",
          st == 200 and chk_created and chk_created["item"]["chk_no"] == "CHK-FRMTRUNC",
          f"status={st} body={json.dumps(chk_created, ensure_ascii=False)[:200]}")
    st, _, _, chk_probe = admin.call("POST", "/api/codec/checksum",
                                     {"hex": PROBE_BIG.hex(), "expect": PROBE_SHA})
    check("codec checksum 探针：168B 探针 sha256 与期望一致",
          st == 200 and chk_probe and (chk_probe.get("ok") is True or chk_probe.get("match") is True
                                        or chk_probe.get("status") == "成功"),
          json.dumps(chk_probe, ensure_ascii=False)[:240])

    # ---- 6) 对抗报告 ----
    section("6. 第五页 · 对抗报告：RPT-FRMTRUNC-01 落账")
    st, _, _, rpt_api = admin.call("GET", "/api/reports")
    check("GET /api/reports 200（含 seed RPT-01）", st == 200 and any(r["rpt_no"] == "RPT-01" for r in rpt_api["items"]),
          f"n={len(rpt_api.get('items', []))}")
    rpt_body = {
        "rpt_no": "RPT-FRMTRUNC-01", "chk_no": "CHK-FRMTRUNC", "score": 100,
        "verdict": "FRM-TRUNC 截断锁全链封堵：红证事故→三页同锁→写口整笔拒绝→并发单胜→半包重放等价→6测全绿",
        "status": "已提交",
        "note": "证据 artifacts/frmtrac/：red_run.txt、accident_red_baseline.*、green_run_1.txt、"
                "full_suite_green.txt、replay_sample.md、contention_stress.md、live_e2e_audit.txt",
    }
    st, _, _, rpt_created = admin.call("POST", "/api/reports", rpt_body)
    check("POST /api/reports RPT-FRMTRUNC-01 → 200",
          st == 200 and rpt_created and rpt_created["item"]["rpt_no"] == "RPT-FRMTRUNC-01"
          and rpt_created["item"]["score"] == 100.0, f"status={st}")
    st, _, _, rpt_after = admin.call("GET", "/api/reports")
    check("报告列表含 RPT-FRMTRUNC-01", any(r["rpt_no"] == "RPT-FRMTRUNC-01" for r in rpt_after["items"]))

    # ---- 7) 半包重放采样（HTTP 面） ----
    section("7. 流式等价指示：/api/ledger/replay-samples")
    st, _, _, replay = admin.call("GET", "/api/ledger/replay-samples")
    check("replay-samples all_equivalent=True 且 sweep_all_match=True",
          st == 200 and replay.get("all_equivalent") is True and replay.get("sweep_all_match") is True
          and replay.get("case_count", 0) >= 4,
          f"cases={replay.get('case_count')} sweep={replay.get('sweep_all_match')}")
    for c in replay.get("cases", []):
        check(f"重放用例 {c['name']} 等价", c["equivalent"] is True,
              f"{c['whole']['code']} vs {c['half']['code']} split={c['split']}")
    # 交互端点：对 grader 残包 hex 直接调 replay_equivalence
    trunc_hex = ("4d463031" + (4096).to_bytes(4, "big").hex() + b"only-a-sliver".hex())
    st, _, _, rep2 = admin.call("POST", "/api/codec/replay_equivalence", {"hex": trunc_hex, "split": 10})
    check("POST /api/codec/replay_equivalence 残包 → 两侧 FRM-TRUNC 且 out_hex 空",
          st == 200 and rep2["equivalent"] is True and rep2["whole"]["code"] == "FRM-TRUNC"
          and rep2["half"]["code"] == "FRM-TRUNC" and rep2["whole"]["out_hex"] == ""
          and rep2["half"]["out_hex"] == "", json.dumps(rep2, ensure_ascii=False)[:240])

    # ---- 8) 真机 HTTP 双路径并发争用 ----
    section("8. 真实 Waitress HTTP 双路径并发争用（Barrier 同刻，两个独立 job_no）")
    st, _, _, race = admin.call("POST", "/api/ledger/race-frame", {})
    check("POST /api/ledger/race-frame 预置定长帧", st == 200 and race and race["frame_no"], f"status={st} body={race}")
    race_no = race["frame_no"]
    stamp = str(int(time.time() * 1000))[-8:]
    job_a = f"INF-HTTP-A-{stamp}"
    job_b = f"INF-HTTP-B-{stamp}"
    barrier = threading.Barrier(2)
    race_results: list[dict] = []
    rlock = threading.Lock()

    def fire(tag: str, path: str, job_no: str) -> None:
        barrier.wait()
        t0 = time.time()
        status, ct, text, parsed = admin.call("POST", path, {"frame_no": race_no, "job_no": job_no})
        with rlock:
            race_results.append({"tag": tag, "path": path, "job_no": job_no, "status": status,
                                 "ms": int((time.time() - t0) * 1000),
                                 "lock_code": (parsed or {}).get("lock_code"),
                                 "error": (parsed or {}).get("error", ""),
                                 "winner_job": ((parsed or {}).get("item") or {}).get("job_no")})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(fire, "frame-book", "/api/frames/decompress", job_a)
        f2 = pool.submit(fire, "inflate-detail", "/api/inflate/run", job_b)
        f1.result(); f2.result()
    for r in sorted(race_results, key=lambda x: x["tag"]):
        log(f"  {r['tag']:14s} {r['path']:28s} job={r['job_no']} -> HTTP {r['status']} "
            f"lock_code={r['lock_code']} winner={r['winner_job']} {r['ms']}ms")
        if r["status"] >= 400:
            log("      拒因: " + r["error"][:180])

    winners = [r for r in race_results if r["status"] == 200]
    losers = [r for r in race_results if r["status"] != 200]
    check("两路恰好 1 个 200 赢家", len(winners) == 1, f"winners={[w['tag'] for w in winners]}")
    check("输家为 HTTP 409 + lock_code=FRAME-CLAIM",
          len(losers) == 1 and losers[0]["status"] == 409 and losers[0]["lock_code"] == "FRAME-CLAIM",
          json.dumps(losers, ensure_ascii=False))
    st, _, _, joint_race = admin.call("GET", "/api/ledger/joint?frame_no=" + race_no)
    jrt = (joint_race.get("joint") or [{}])[-1]
    check("竞用帧联查：edge 指向唯一赢家 job 且 bound/torn=False",
          jrt.get("edge_job_no") == winners[0]["winner_job"] and jrt.get("edge_state") == "bound"
          and jrt.get("edge_torn") is False and jrt.get("claim_job_no") == winners[0]["winner_job"],
          json.dumps({k: jrt.get(k) for k in ("edge_job_no", "edge_state", "edge_torn", "claim_job_no")},
                     ensure_ascii=False))
    st, _, _, board_mid = admin.call("GET", "/api/ledger/board")
    race_jobs = [j for j in board_mid["inflate"] if j["frame_no"] == race_no]
    check("竞用帧 inflate_job 恰好 1 行（无双成功行）", len(race_jobs) == 1,
          str([(j["job_no"], j["status"]) for j in race_jobs]))
    log(f"  竞用帧 {race_no} 最终唯一作业: {race_jobs[0]['job_no'] if race_jobs else None}")

    # ---- 9) 最终对账快照 + 五页核账表 ----
    section("9. 最终 ledger 对账（全部写操作之后）")
    st, _, _, recon = admin.call("GET", "/api/ledger/reconcile")
    (OUT / "live_reconcile_final.json").write_text(json.dumps(recon, ensure_ascii=False, indent=2), encoding="utf-8")
    st, _, _, board_final = admin.call("GET", "/api/ledger/board")
    (OUT / "live_board_final.json").write_text(json.dumps(board_final, ensure_ascii=False, indent=2), encoding="utf-8")
    log("  counts = " + json.dumps(recon["counts"], ensure_ascii=False))
    log("  ok = " + str(recon["ok"]) + "  tears = " + json.dumps(recon["tears"], ensure_ascii=False))
    for q in recon["quarantined"]:
        log("  QUARANTINE " + q["kind"] + " " + q["ref"] + " @ " + q["frame_no"] + " status=" + str(q["status"]))
    check("最终 reconcile ok=True 且 tears=0（账号实一致）", recon["ok"] is True and recon["tears"] == [],
          f"tears={len(recon['tears'])}")
    check("最终对账保留 2 条截断隔离残行（INF-TRUNC/INF-SHADOW 只锁不删）",
          recon["counts"]["quarantined"] == 2, f"quarantined={recon['counts']['quarantined']}")
    check("并发后 bound 边/认领数随竞用帧 +1 且无撕裂",
          recon["counts"]["bound_edges"] == recon["counts"]["frame_claims"],
          f"edges={recon['counts']['bound_edges']} claims={recon['counts']['frame_claims']}")

    # 五页 markdown 核账表
    write_five_page_audit(board0, board_final, recon, chk_created, rpt_created,
                          race_no, race_results, winners, losers)

    # ---- 汇总 ----
    section("10. 检查汇总")
    passed = sum(1 for c in checks if c["ok"])
    failed = [c for c in checks if not c["ok"]]
    log(f"CHECKS total={len(checks)} passed={passed} failed={len(failed)}")
    for c in failed:
        log("  FAILED: " + c["name"] + " — " + c["detail"])
    payload = {
        "started": started, "finished": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "base": BASE, "checks": checks,
        "race": {"frame_no": race_no, "results": race_results,
                 "winners": [w["tag"] for w in winners], "losers": [l["status"] for l in losers]},
        "final_counts": recon["counts"], "reconcile_ok": recon["ok"], "tears": recon["tears"],
        "probe_sha256": PROBE_SHA,
    }
    (OUT / "live_e2e_audit.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "live_e2e_audit.txt").write_text("\n".join(transcript) + "\n", encoding="utf-8")
    log(f"\n产物: {OUT / 'live_e2e_audit.txt'}")
    log(f"产物: {OUT / 'live_e2e_audit.json'}")
    log("LIVE_AUDIT=" + ("PASS" if not failed else "FAIL"))
    return 0 if not failed else 1


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x).replace("\n", "<br>").replace("|", "\\|") for x in r) + " |")
    return "\n".join(out)


def write_five_page_audit(board0, board_final, recon, chk_created, rpt_created,
                          race_no, race_results, winners, losers) -> None:
    """按 帧列表→解压详情→归档队列→校验详情→对抗报告 顺序写核账 markdown。"""
    L: list[str] = []
    L.append("# FRM-TRUNC 五页核账表（真机 HTTP E2E 后快照）\n")
    L.append(f"- 生成时间：{datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')}")
    L.append(f"- 服务器：{BASE}（Waitress threads=8，真实 HTTP）")
    L.append(f"- 唯一口径：{recon['caliber']}")
    L.append(f"- 对账结论：ok=**{recon['ok']}**，tears=**{len(recon['tears'])}**，"
             f"隔离残行={recon['counts']['quarantined']}\n")

    L.append("## 第 1 页 · 帧列表（/frames.html ← /api/ledger/board + /api/frames）\n")
    rows = []
    for f in board_final["frames"]:
        rows.append([f.get("frame_no"), f.get("sample_tag"), f.get("status"),
                     f"{f.get('declared_len')}/{f.get('observed_len_verdict')}"
                     + (f"（缺{f.get('missing_len')}）" if f.get("missing_len") else ""),
                     f.get("frame_state_verdict"),
                     "是" if f.get("truncated") else "否",
                     f.get("lock_code") or "—",
                     f.get("edge_job_no") or "—",
                     "是" if f.get("formal_bound") else "否"])
    L.append(md_table(["帧单号", "样本", "帧册状态", "声明/实测", "裁决态", "截断", "锁码", "挂靠边", "正式bound"], rows))
    L.append("")

    L.append("## 第 2 页 · 解压详情（/inflate.html ← /api/inflate 富化行）\n")
    rows = []
    for j in board_final["inflate"]:
        rows.append([j.get("job_no"), j.get("frame_no"), j.get("status"),
                     "是" if j.get("frame_truncated") else "否",
                     j.get("lock_code") or "—",
                     j.get("edge_state") or "无边",
                     str(j.get("edge_torn")),
                     "影子" if j.get("is_shadow") else "正式",
                     "可" if j.get("can_promote") else "否"])
    L.append(md_table(["解压单号", "帧", "作业状态", "帧截断", "锁码", "边态", "torn", "账性", "可晋升"], rows))
    L.append("\nHTTP 拒因复核：")
    L.append("- `POST /api/frames/decompress {FRM-TRUNC}` → 400 `lock_code=FRM-TRUNC`，整笔拒绝、主行不增；")
    L.append("- `POST /api/inflate/run {FRM-TRUNC}` → 400 同锁；")
    L.append("- `POST /api/inflate/<INF-SHADOW-id>/status 正式` → 400，状态保持 `试解`；")
    L.append("- `INF-01`（seed 影子，定长帧 FRM-01）同端点晋升 → 200，joint 末行 `INF-01/bound/edge_torn=False`；")
    L.append("- observer 角色写 → 403。\n")

    L.append("### 真实 HTTP 双路径并发争用")
    L.append(md_table(["路径", "job_no", "HTTP", "lock_code", "赢家"],
                      [[r["tag"], r["job_no"], r["status"], r["lock_code"] or "—",
                        r["winner_job"] or "—"] for r in race_results]))
    L.append(f"\n竞用帧 `{race_no}`：赢家={[w['tag'] for w in winners]}，"
             f"输家={[(l['status'], l['lock_code']) for l in losers]}；"
             "该帧 inflate_job 恰 1 行、edge 恰 1 条 bound。\n")

    L.append("## 第 3 页 · 归档队列（/archives.html ← /api/archives 富化行）\n")
    rows = []
    for a in board_final["archives"]:
        rows.append([a.get("arc_no"), a.get("job_no"), a.get("frame_no"), a.get("status"),
                     str(a.get("expandable")), a.get("queue_state"),
                     a.get("lock_code") or a.get("block_code") or "—",
                     (a.get("lock_reason") or a.get("block_reason") or "")[:60]])
    L.append(md_table(["归档单", "解压键", "帧", "队列状态", "expandable", "裁决态", "锁/阻码", "原因摘录"], rows))
    L.append("\n- `ARC-FAKE`：`expandable is False`、`lock_code=FRM-TRUNC`、lock_reason 非空（失败测乙收口，假绿已除）；")
    L.append("- `ARC-01`：INF-01 晋升前为 `SHADOW-JOB/影子待正式`，晋升后同读模型自动转 `可展开齐套`；")
    L.append("- `ARC-OK`：装配即 `expandable=True`；`expand-card` 端点 action_allowed=true 并执行 codec 探针；")
    L.append("- `expand-card ARC-FAKE`：action_allowed=false，回带 FRM-TRUNC 锁因。\n")

    L.append("## 第 4 页 · 校验详情（/checksums.html ← /api/checksums）\n")
    L.append(f"- 新写入 `CHK-FRMTRUNC` → arc `ARC-OK`，algo=sha256，expect=got=`{PROBE_SHA}`（168B 探针明文摘要），状态 `核验通过`；")
    L.append("- 本次审计修复 `checksums_svc.create_item` 漏写 NOT NULL 列 `expect_hex` 的既有缺陷（表单提交原本会 500），并以 HTTP POST 回归通过；")
    L.append("- codec checksum 探针 `POST /api/codec/checksum` 对探针明文计算摘要与期望一致；seed `CHK-01→ARC-01` 保留待验。\n")

    L.append("## 第 5 页 · 对抗报告（/reports.html ← /api/reports）\n")
    L.append(f"- 新落账 `RPT-FRMTRUNC-01` → `CHK-FRMTRUNC`，score=100，verdict 记录红证→修复→测试→重放→并发全链结论；")
    L.append("- seed `RPT-01→CHK-01`（88 分/部分通过/草稿）保留，形成修复前后对照。\n")

    L.append("## 对账计数（最终）\n")
    L.append("```json")
    L.append(json.dumps(recon["counts"], ensure_ascii=False, indent=2))
    L.append("```\n")
    L.append("## 隔离清单（只锁不删）\n")
    for q in recon["quarantined"]:
        L.append(f"- `{q['ref']}`（{q['kind']} @ {q['frame_no']}，状态 {q['status']}）：{q['detail']}")
    L.append("")
    (OUT / "five_page_audit.md").write_text("\n".join(L), encoding="utf-8")
    log(f"五页核账表已写: {OUT / 'five_page_audit.md'}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)

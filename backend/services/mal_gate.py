# -*- coding: utf-8 -*-
"""联读门闩 · 畸形字节流对抗编解码台。"""
from __future__ import annotations
from typing import Any
from db import connect
from services.codec_core import probe_chain, stream_selfcheck
from services import frame_gate


def snapshot(ref: str = "") -> dict[str, Any]:
    with connect() as conn:
        packs = {
            "samples": conn.execute("SELECT * FROM sample_inbound ORDER BY id DESC LIMIT 8").fetchall(),
            "frames": conn.execute("SELECT * FROM frame_parse ORDER BY id DESC LIMIT 8").fetchall(),
            "inflate": conn.execute("SELECT * FROM inflate_job ORDER BY id DESC LIMIT 8").fetchall(),
            "archives": conn.execute("SELECT * FROM archive_expand ORDER BY id DESC LIMIT 8").fetchall(),
            "checksums": conn.execute("SELECT * FROM checksum_verify ORDER BY id DESC LIMIT 8").fetchall(),
            "reports": conn.execute("SELECT * FROM fight_report ORDER BY id DESC LIMIT 8").fetchall(),
            "releases": conn.execute("SELECT * FROM release_sign ORDER BY id DESC LIMIT 8").fetchall(),
        }
        frames_d = [dict(r) for r in packs["frames"]]
        inflate_d = [dict(r) for r in packs["inflate"]]
        archive_d = [dict(r) for r in packs["archives"]]
        inflate_annot = [frame_gate.recheck_inflate_row(conn, j) for j in inflate_d]
        archive_annot = [frame_gate.recheck_archive_row(conn, a) for a in archive_d]
        frame_annot = []
        for f in frames_d:
            d = dict(f)
            lock = frame_gate.frame_lock_state(f)
            d["trunc_lock"] = lock["trunc_lock"]
            d["inflatable"] = lock["inflatable"]
            d["lock_reason"] = lock["reason"]
            frame_annot.append(d)
    out = {k: [dict(r) for r in rows] for k, rows in packs.items()}
    out["frames"] = frame_annot
    out["inflate"] = inflate_annot
    out["archives"] = archive_annot
    checks = []
    for k, rows in out.items():
        ok = bool(rows)
        checks.append({
            "title": k,
            "ok": ok,
            "detail": ("已有记录" if ok else "尚无记录") + (f" · 引用={ref}" if ref else ""),
        })
    from services.rules import rules_bundle
    locks = frame_gate.lock_snapshot()
    return {
        "ref": ref,
        "pages": out,
        "rules": rules_bundle(),
        "locks": locks,
        "readiness": {
            "summary_zh": "编解码链齐套概览（截断锁同键三页同锁）",
            "checks": checks,
        },
    }


def triage() -> dict[str, Any]:
    items = []
    snap = snapshot()
    for c in snap["readiness"]["checks"]:
        if not c["ok"]:
            items.append({"kind": "缺册", "ref": c["title"], "text": c["detail"]})
    for slug, _, table, title, *_ in [('samples', 'samples_svc', 'sample_inbound', '样本入库', 'sample_tag', 'blob_kind', 'size_bytes', ['sample_tag', 'blob_kind', 'size_bytes', 'fixture_path']), ('frames', 'frames_svc', 'frame_parse', '魔数与帧解析', 'frame_no', 'sample_tag', 'magic_hex', ['frame_no', 'sample_tag', 'magic_hex', 'payload_len']), ('inflate', 'inflate_svc', 'inflate_job', '压缩层解压', 'job_no', 'frame_no', 'algo', ['job_no', 'frame_no', 'algo', 'ratio']), ('archives', 'archives_svc', 'archive_expand', '归档展开', 'arc_no', 'job_no', 'inner_count', ['arc_no', 'job_no', 'inner_count', 'depth']), ('checksums', 'checksums_svc', 'checksum_verify', '校验和核验', 'chk_no', 'arc_no', 'algo', ['chk_no', 'arc_no', 'algo', 'expect_hex', 'got_hex']), ('reports', 'reports_svc', 'fight_report', '对抗报告', 'rpt_no', 'chk_no', 'score', ['rpt_no', 'chk_no', 'score', 'verdict']), ('releases', 'releases_svc', 'release_sign', '放行签发', 'rel_no', 'rpt_no', 'signer', ['rel_no', 'rpt_no', 'signer', 'seal'])]:
        with connect() as conn:
            bad = conn.execute(
                f"SELECT count(*) AS c FROM {table} WHERE status IN ('失败','坏魔数','截断','越界')"
            ).fetchone()["c"]
        if bad:
            items.append({"kind": "对抗未闭", "ref": title, "text": f"有{bad}条失败或畸形态"})

    # 截断锁对账：帧册截断帧 → 解压边/归档边同键必须同锁
    locks = snap["locks"]
    for fno, lock in locks["frame_locks"].items():
        if lock["trunc_lock"]:
            items.append({"kind": "截断锁", "ref": fno, "text": lock["reason"]})
    for j in locks["inflate_locks"]:
        if j["trunc_lock"]:
            items.append({"kind": "解压拒因", "ref": j["job_no"], "text": j["reason"]})
    for a in locks["archive_locks"]:
        if a.get("trunc_lock"):
            # 已落正式归档行却被对账压红：假绿（正常门闩下不应出现，出现即账实撕裂）
            items.append({"kind": "归档假绿拦截", "ref": str(a.get("arc_no") or ""),
                          "text": a.get("lock_reason", "截断锁未解除")})
    for rj in locks["inflate_rejects"][:20]:
        items.append({"kind": "解压拒因流水", "ref": str(rj.get("frame_no") or ""),
                      "text": str(rj.get("reason") or "")})
    for rj in locks["archive_rejects"][:20]:
        items.append({"kind": "归档拒因流水", "ref": str(rj.get("job_no") or ""),
                      "text": str(rj.get("reason") or "")})
    from services.rules import all_rule_entries
    for e in all_rule_entries():
        if e.get("status") in {"草稿", "试解", "失败"}:
            items.append({"kind": "规则提示", "ref": e["slug"], "text": e["hint"]})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    t = triage()
    from services.rules import rules_bundle
    stream = stream_selfcheck()
    return {
        "title": "畸形字节流对抗编解码台",
        "triage": t,
        "chain": "样本入库 → 魔数帧解析 → 压缩解压 → 归档展开 → 校验核验 → 对抗报告 → 放行签发",
        "rules": rules_bundle(),
        "stream_equiv": stream,
    }


def run_probe(hex_payload: str, expect: str = "") -> dict[str, Any]:
    data = bytes.fromhex(hex_payload.replace(" ", "")) if hex_payload else b""
    return probe_chain(data, expect or None)

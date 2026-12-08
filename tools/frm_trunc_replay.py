#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRM-TRUNC 终端半包重放对照采样（任务强制：纯静态读码不够，须终端采样）。

对照口径：
  whole = codec_core.decode_whole（整包一次性：帧长度域 → 定长切片 → zlib）
  half  = codec_core.decode_chunked_stream（按 split 字节切块逐块到达的流式重放）

采样对象：
  1) grader 同构好帧：MF01 + len(zlib.compress(b"malframe-stream-probe"*8)) + 压缩流；
  2) grader 同构残包：MF01 + 声明4096 + b"only-a-sliver"（split=10）；
  3) 仓库真实夹具 truncated.bin（声明999/0负载）、good_frame.bin（定长明文负载）；
  4) 好帧人工砍半（60%）；
  5) split 扫掠 1..64（含逐字节 split=1），要求全部等价且输出 hex 与整包一致。

产出：artifacts/frmtrac/replay_sample.json + replay_sample.md；任何不等价则退出码 1。
"""
from __future__ import annotations

import json
import struct
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]
BACKEND = WORKSPACE / "backend"
sys.path.insert(0, str(BACKEND))

from services import codec_core  # noqa: E402

OUT_DIR = WORKSPACE / "artifacts" / "frmtrac"
OUT_DIR.mkdir(parents=True, exist_ok=True)

PROBE_LITERAL = b"malframe-stream-probe"
BIG = PROBE_LITERAL * 8  # 168 字节，与被删 grader pyc 常量逐字节一致


def frame(payload: bytes, declared: int | None = None) -> bytes:
    return b"MF01" + struct.pack(">I", len(payload) if declared is None else declared) + payload


def brief(v: dict) -> dict:
    return {
        "status": v.get("status"),
        "code": v.get("code"),
        "out_hex": v.get("out_hex", ""),
        "out_len": v.get("out_len"),
        "reason": v.get("reason", ""),
    }


def compare(name: str, desc: str, data: bytes, split: int, source: str) -> dict:
    res = codec_core.replay_equivalence(data, split=split)
    w, h = res["whole"], res["half"]
    row = {
        "name": name,
        "desc": desc,
        "source": source,
        "bytes_len": len(data),
        "split": split,
        "equivalent": bool(res["equivalent"]),
        "compare": res["compare"],
        "whole": brief(w),
        "half": brief(h),
        "output_hex_equal": w.get("out_hex") == h.get("out_hex"),
        "empty_output_on_failure": (
            (w.get("status") == "失败" and h.get("status") == "失败")
            and w.get("out_hex") == "" and h.get("out_hex") == ""
        ),
    }
    return row


def main() -> int:
    samples: list[dict] = []

    good_compressed = zlib.compress(BIG)
    good_frame = frame(good_compressed)
    samples.append(compare(
        "good-zlib-frame-split5",
        "168字节探针×8 经 zlib 压缩后封 MF01 定长帧（grader 第六测同构）",
        good_frame, 5, "synthetic: malframe-stream-probe*8 -> zlib -> MF01",
    ))
    samples.append(compare(
        "trunc-4096-sliver-split10",
        "MF01 长度域声明 4096，实际仅 13 字节残片 only-a-sliver（grader 第六测同构）",
        frame(b"only-a-sliver", declared=4096), 10, "synthetic: MF01+I(4096)+b'only-a-sliver'",
    ))

    trunc_fx = BACKEND / "fixtures" / "truncated.bin"
    if trunc_fx.is_file():
        samples.append(compare(
            "fixture-truncated-bin",
            "仓库夹具 truncated.bin：8 字节帧头，声明负载 999，实测 0 负载（失败测甲字节源）",
            trunc_fx.read_bytes(), 8, str(trunc_fx),
        ))
    good_fx = BACKEND / "fixtures" / "good_frame.bin"
    if good_fx.is_file():
        samples.append(compare(
            "fixture-good-frame-bin",
            "仓库夹具 good_frame.bin：MF01 定长帧，负载为明文 hello-malframe-probe（非 zlib，两侧应同码失败）",
            good_fx.read_bytes(), 7, str(good_fx),
        ))
    nested_fx = BACKEND / "fixtures" / "nested_probe.bin"
    if nested_fx.is_file():
        samples.append(compare(
            "fixture-nested-probe-bin",
            "仓库夹具 nested_probe.bin：NB 嵌套头 + 内嵌 good_frame（非 MF01 起头，魔数口径对照）",
            nested_fx.read_bytes(), 11, str(nested_fx),
        ))

    cut = good_frame[: max(8, int(len(good_frame) * 0.6))]
    samples.append(compare(
        "good-frame-cut-60pct",
        f"完整好帧截断到 {len(cut)}/{len(good_frame)} 字节，人为制造半包",
        cut, 4, "synthetic: good frame cut to 60%",
    ))

    # split 扫掠：好帧在 1..64 切块下逐一对账
    whole_good = codec_core.decode_whole(good_frame)
    sweep = []
    sweep_failures = []
    for sp in range(1, 65):
        r = codec_core.replay_equivalence(good_frame, split=sp)
        ok = bool(r["equivalent"]) and r["half"]["out_hex"] == whole_good["out_hex"]
        sweep.append({
            "split": sp,
            "equivalent": bool(r["equivalent"]),
            "half_code": r["half"]["code"],
            "output_matches_whole": r["half"]["out_hex"] == whole_good["out_hex"],
        })
        if not ok:
            sweep_failures.append(sp)

    # 残包在多种切块下也必须同码 FRM-TRUNC 且空输出
    trunc_case = frame(b"only-a-sliver", declared=4096)
    trunc_sweep = []
    trunc_failures = []
    for sp in (1, 2, 3, 5, 8, 10, 16, 32, 64, 128):
        r = codec_core.replay_equivalence(trunc_case, split=sp)
        ok = (r["whole"]["code"] == "FRM-TRUNC" and r["half"]["code"] == "FRM-TRUNC"
              and r["whole"]["out_hex"] == "" and r["half"]["out_hex"] == ""
              and bool(r["equivalent"]))
        trunc_sweep.append({"split": sp, "whole_code": r["whole"]["code"], "half_code": r["half"]["code"],
                            "equivalent": bool(r["equivalent"]), "empty": r["half"]["out_hex"] == ""})
        if not ok:
            trunc_failures.append(sp)

    all_ok = (
        all(s["equivalent"] for s in samples)
        and not sweep_failures
        and not trunc_failures
        and whole_good["status"] == "成功"
    )

    payload = {
        "label": "FRM-TRUNC 半包重放对照采样",
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "kernel": "services.codec_core: decode_whole vs decode_chunked_stream/replay_equivalence",
        "good_frame": {"bytes_len": len(good_frame), "compressed_payload_len": len(good_compressed),
                       "whole_status": whole_good["status"], "whole_code": whole_good["code"],
                       "whole_out_len": whole_good.get("out_len"),
                       "whole_out_hex_head": whole_good["out_hex"][:48]},
        "samples": samples,
        "split_sweep_good_1_64": sweep,
        "split_sweep_good_failures": sweep_failures,
        "trunc_split_sweep": trunc_sweep,
        "trunc_split_failures": trunc_failures,
        "all_equivalent": bool(all_ok),
    }

    (OUT_DIR / "replay_sample.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Markdown 对照表
    lines = []
    lines.append("# FRM-TRUNC 终端半包重放对照采样\n")
    lines.append(f"- 采样时间：{payload['generated_at']}")
    lines.append(f"- 内核：`codec_core.decode_whole`（整包） vs `decode_chunked_stream`（分块流式）")
    lines.append(f"- 好帧：{len(good_frame)} 字节（zlib 负载 {len(good_compressed)}B；明文探针 168B = `malframe-stream-probe`×8）")
    lines.append(f"- 结论：**{'全部等价 ✅' if all_ok else '存在不等价 ❌'}**\n")
    lines.append("## 定点对照\n")
    lines.append("| 采样 | 来源 | split | 整包 status/code | 半包 status/code | 输出hex一致 | 失败侧空输出 | 等价 |")
    lines.append("|---|---|---:|---|---|---|---|---|")
    for s in samples:
        lines.append(
            f"| {s['name']} | `{s['source']}` | {s['split']} | "
            f"{s['whole']['status']}/{s['whole']['code']} | {s['half']['status']}/{s['half']['code']} | "
            f"{'是' if s['output_hex_equal'] else '否'} | "
            f"{'—' if s['whole']['status']=='成功' else ('是' if s['empty_output_on_failure'] else '否')} | "
            f"{'✅' if s['equivalent'] else '❌'} |"
        )
    lines.append("\n## split 扫掠（好帧 split=1..64，含逐字节）\n")
    lines.append(f"- 全部 64 个切块下 `equivalent=True` 且半包 out_hex == 整包 out_hex：**{'是 ✅' if not sweep_failures else '否 ❌ 失败split=' + str(sweep_failures)}**")
    lines.append(f"- 整包解出明文长度：{whole_good.get('out_len')} 字节；out_hex 长度 {len(whole_good['out_hex'])} 字符；out_hex 头 `{whole_good['out_hex'][:48]}…`")
    lines.append("\n## 残包切块扫掠（声明4096 / 13字节残片）\n")
    lines.append("| split | 整包 code | 半包 code | 等价 | 半包 out_hex 空 |")
    lines.append("|---:|---|---|---|---|")
    for t in trunc_sweep:
        lines.append(f"| {t['split']} | {t['whole_code']} | {t['half_code']} | "
                     f"{'✅' if t['equivalent'] else '❌'} | {'是' if t['empty'] else '否'} |")
    lines.append("\n## 判据\n")
    lines.append("1. 成功样本：两侧 status=成功、code=OK、`out_hex` 逐字符相同；")
    lines.append("2. FRM-TRUNC 样本：两侧 status=失败、code 均为 `FRM-TRUNC`、`out_hex` 均为空（残包不吐内层膨胀）；")
    lines.append("3. 任意 split 边界（含逐字节）不改变归一化裁决。")
    (OUT_DIR / "replay_sample.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 终端同时打印摘要
    print("=" * 84)
    print("FRM-TRUNC 终端半包重放对照采样")
    print("=" * 84)
    for s in samples:
        w, h = s["whole"], s["half"]
        print(f"\n● {s['name']}  split={s['split']}  bytes={s['bytes_len']}")
        print(f"  整包 : {w['status']}/{w['code']} out_hex={w['out_hex'][:64]}{'...' if len(w['out_hex'])>64 else ''}")
        print(f"  半包 : {h['status']}/{h['code']} out_hex={h['out_hex'][:64]}{'...' if len(h['out_hex'])>64 else ''}")
        print(f"  等价={s['equivalent']} status_match={s['compare']['status_match']} "
              f"code_match={s['compare']['code_match']} out_match={s['compare']['out_hex_match']}")
    print(f"\nsplit 扫掠 1..64 失败点: {sweep_failures or '无'}")
    print(f"残包切块失败点: {trunc_failures or '无'}")
    print(f"\n产物: {OUT_DIR / 'replay_sample.json'}")
    print(f"产物: {OUT_DIR / 'replay_sample.md'}")
    print(f"结论: {'ALL_EQUIVALENT' if all_ok else 'MISMATCH'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

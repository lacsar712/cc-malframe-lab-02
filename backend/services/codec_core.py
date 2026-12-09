# -*- coding: utf-8 -*-
"""畸形字节流编解码内核：魔数/帧/压缩/归档/校验。"""
from __future__ import annotations

import hashlib
import struct
import zlib
from typing import Any

MAGIC_MF = b"MF01"
ZIP_SIG = b"PK\x03\x04"
ZLIB_SIGS = (b"\x78\x9c", b"\x78\x01", b"\x78\xda")
BOMB_CHUNK = 16
BOMB_REPEAT_LIMIT = 48
MAX_ARCHIVE_DEPTH = 6
MAX_INNER_OFFSET = 1_000_000


def _fail(reason: str) -> dict[str, Any]:
    return {"status": "失败", "reason": reason}


def _ok(**kw: Any) -> dict[str, Any]:
    out = {"status": "成功"}
    out.update(kw)
    return out


def sniff_magic(data: bytes) -> dict[str, Any]:
    try:
        if not data:
            return _fail("空输入无法嗅探魔数")
        head = data[:8]
        if data.startswith(MAGIC_MF):
            return _ok(magic="MF01", kind="malframe帧", detail="识别为台内标准帧头")
        if data.startswith(ZIP_SIG):
            return _ok(magic="PK0304", kind="zip归档", detail="识别为ZIP本地头")
        for sig in ZLIB_SIGS:
            if data.startswith(sig):
                return _ok(magic=sig.hex(), kind="zlib流", detail="识别为zlib压缩头")
        if data[:2] == b"NB":
            return _ok(magic="NB", kind="嵌套标记", detail="识别为嵌套归档探针")
        return _fail("未知或损坏魔数：" + head.hex())
    except Exception as exc:
        return _fail("嗅探异常：" + str(exc))


def parse_frame(data: bytes) -> dict[str, Any]:
    try:
        if len(data) < 8:
            return _fail("截断：长度不足8字节帧头")
        if not data.startswith(MAGIC_MF):
            sniff = sniff_magic(data)
            return _fail("非MF01帧：" + str(sniff.get("reason") or sniff.get("magic")))
        payload_len = struct.unpack(">I", data[4:8])[0]
        need = 8 + payload_len
        if len(data) < need:
            return _fail(f"截断：声明负载{payload_len}字节但仅收到{len(data)-8}")
        if payload_len > 2_000_000:
            return _fail("帧长过大，拒绝解析")
        payload = data[8:need]
        return _ok(payload_len=payload_len, payload_hex=payload[:64].hex(), rest=len(data) - need)
    except struct.error:
        return _fail("帧头长度字段损坏")
    except Exception as exc:
        return _fail("帧解析异常：" + str(exc))


def _bomb_score(blob: bytes) -> int:
    if len(blob) < BOMB_CHUNK * 2:
        return 0
    first = blob[:BOMB_CHUNK]
    reps = 0
    for i in range(0, len(blob) - BOMB_CHUNK, BOMB_CHUNK):
        if blob[i : i + BOMB_CHUNK] == first:
            reps += 1
    return reps


def _frame_body(data: bytes) -> dict[str, Any]:
    """剥 MF01 帧头；帧截断/坏魔数直接失败，绝不把残包当整层膨胀。"""
    if data.startswith(MAGIC_MF):
        inner = parse_frame(data)
        if inner.get("status") != "成功":
            return inner
        body = data[8 : 8 + int(inner["payload_len"])]
        return _ok(body=body, payload_len=int(inner["payload_len"]))
    return _ok(body=data, payload_len=None)


def _inflate_once(data: bytes) -> dict[str, Any]:
    """整包一次性解压（基准路径）。"""
    try:
        out = zlib.decompress(data)
    except zlib.error as exc:
        return _fail("zlib解压失败：" + str(exc))
    reps = _bomb_score(out)
    if reps >= BOMB_REPEAT_LIMIT:
        return _fail(f"疑似zip炸弹：重复块{reps}次超阈值{BOMB_REPEAT_LIMIT}")
    ratio = (len(out) / max(len(data), 1)) if data else 0
    return _ok(out=out, out_len=len(out), ratio=round(ratio, 3), preview=out[:32].hex())


def _inflate_stream(data: bytes, chunk_size: int = 16) -> dict[str, Any]:
    """分块流式解压：半包重放走同一条 decompressobj 链，不产生独立内层计数。"""
    dec = zlib.decompressobj()
    pieces: list[bytes] = []
    try:
        for i in range(0, len(data), chunk_size):
            pieces.append(dec.decompress(data[i : i + chunk_size]))
        pieces.append(dec.flush())
    except zlib.error as exc:
        return _fail("zlib流式解压失败：" + str(exc))
    out = b"".join(pieces)
    if not dec.eof:
        return _fail("流式解压未收束：压缩流截断，残包不可当整层")
    reps = _bomb_score(out)
    if reps >= BOMB_REPEAT_LIMIT:
        return _fail(f"疑似zip炸弹：重复块{reps}次超阈值{BOMB_REPEAT_LIMIT}")
    ratio = (len(out) / max(len(data), 1)) if data else 0
    return _ok(out=out, out_len=len(out), ratio=round(ratio, 3), preview=out[:32].hex(),
               chunks=(len(data) + chunk_size - 1) // chunk_size if data else 0)


def inflate_layer(data: bytes) -> dict[str, Any]:
    try:
        if not data:
            return _fail("空输入无法解压")
        framed = _frame_body(data)
        if framed.get("status") != "成功":
            return framed
        body = framed["body"]
        if not body:
            return _fail("空输入无法解压")
        one = _inflate_once(body)
        if one.get("status") != "成功":
            return one
        stream = _inflate_stream(body)
        if stream.get("status") != "成功":
            return stream
        # 半包重放与整包流式必须硬等价：对不上即判失败，不收部分结果
        if one["out"] != stream["out"] or one["out_len"] != stream["out_len"]:
            return _fail("流式等价校验失败：整包与分块输出不一致")
        return _ok(
            out_len=one["out_len"],
            ratio=one["ratio"],
            preview=one["preview"],
            stream_chunks=stream["chunks"],
            stream_equiv=True,
        )
    except Exception as exc:
        return _fail("解压异常：" + str(exc))


def stream_equivalence(data: bytes, chunk_size: int = 16) -> dict[str, Any]:
    """同一输入：整包一次解压 vs 分块流式，逐字节对账。"""
    try:
        framed = _frame_body(data)
        if framed.get("status") != "成功":
            res = dict(framed)
            res["hard_pass"] = False
            return res
        body = framed["body"]
        one = _inflate_once(body)
        stream = _inflate_stream(body, chunk_size)
        hard_pass = (
            one.get("status") == "成功"
            and stream.get("status") == "成功"
            and one["out"] == stream["out"]
            and one["out_len"] == stream["out_len"]
        )
        if not hard_pass:
            reason = one.get("reason") or stream.get("reason") or "整包与分块输出不一致"
            res = _fail("流式等价未过：" + reason)
            res["hard_pass"] = False
            res["one_shot_status"] = one.get("status")
            res["stream_status"] = stream.get("status")
            res["one_shot_len"] = one.get("out_len")
            res["stream_len"] = stream.get("out_len")
            return res
        return _ok(
            hard_pass=True,
            one_shot_status=one.get("status"),
            stream_status=stream.get("status"),
            one_shot_len=one.get("out_len"),
            stream_len=stream.get("out_len"),
            stream_chunks=stream.get("chunks"),
            reason="",
        )
    except Exception as exc:
        return _fail("流式等价自检异常：" + str(exc)) | {"hard_pass": False}


def stream_selfcheck() -> dict[str, Any]:
    """台内固定向量自检：整包、多切片、半包（截断帧）三路对账。"""
    import os
    # 高熵负载避免触发炸弹重复块阈值，同时保证 zlib 流足够长可切半包
    payload = os.urandom(8192)
    z = zlib.compress(payload, 9)
    frame = MAGIC_MF + struct.pack(">I", len(z)) + z
    half = frame[: 8 + max(1, len(z) // 2)]
    vectors = [
        ("整包zlib", z, 16),
        ("整帧MF01", frame, 16),
        ("细切片MF01", frame, 7),
        ("半包截断帧", half, 16),
    ]
    checks = []
    all_pass = True
    for name, blob, cs in vectors:
        r = stream_equivalence(blob, cs)
        if name == "半包截断帧":
            # 半包必须与整包同语义：两路皆败且不得产出内层计数
            ok = r.get("status") == "失败" and "out_len" not in r
            r["expected"] = "截断失败且无内层计数"
        else:
            ok = bool(r.get("hard_pass"))
            r["expected"] = "整包/流式逐字节一致"
        r["vector"] = name
        r["pass"] = ok
        all_pass = all_pass and ok
        checks.append(r)
    return {"hard_pass": all_pass, "checks": checks}


def expand_archive(data: bytes, depth: int = 0) -> dict[str, Any]:
    try:
        if depth > MAX_ARCHIVE_DEPTH:
            return _fail(f"嵌套过深：超过{MAX_ARCHIVE_DEPTH}层")
        if not data:
            return _fail("空归档无法展开")
        if data.startswith(b"NB"):
            if len(data) < 12:
                return _fail("嵌套头截断")
            inner_off = struct.unpack(">I", data[4:8])[0]
            inner_len = struct.unpack(">I", data[8:12])[0]
            if inner_off < 0 or inner_len < 0:
                return _fail("内层偏移为负")
            if inner_off > MAX_INNER_OFFSET:
                return _fail("内层偏移越界")
            end = inner_off + inner_len
            if end > len(data):
                return _fail("内层切片越界出界")
            inner = data[inner_off:end]
            child = expand_archive(inner, depth + 1)
            if child.get("status") != "成功":
                return child
            return _ok(depth=depth + 1, inner_len=inner_len, child=child)
        if data.startswith(ZIP_SIG):
            return _ok(depth=depth, kind="zip", note="基线仅标记zip载荷，不执行写盘展开")
        sniff = sniff_magic(data)
        if sniff.get("status") == "成功" and sniff.get("kind") == "malframe帧":
            pf = parse_frame(data)
            if pf.get("status") != "成功":
                # 截断/坏帧不得包装成归档成功，避免内层计数被污染
                return _fail("归档帧解析未过：" + str(pf.get("reason")))
            return _ok(depth=depth, kind="frame", frame=pf)
        return _fail("不支持的归档形态")
    except Exception as exc:
        return _fail("归档展开异常：" + str(exc))


def checksum_ok(data: bytes, expect: str | None) -> dict[str, Any]:
    try:
        if data is None:
            return _fail("无数据可校验")
        digest = hashlib.sha256(data).hexdigest()
        if expect:
            exp = expect.strip().lower().replace("sha256:", "")
            if digest != exp:
                return _fail(f"校验不匹配：期望{exp[:16]}…实际{digest[:16]}…")
        return _ok(algo="sha256", digest=digest)
    except Exception as exc:
        return _fail("校验异常：" + str(exc))


def load_fixture(path: str) -> dict[str, Any]:
    """从试档路径读取字节并做首轮嗅探（供服务层联调）。"""
    try:
        from pathlib import Path

        fp = Path(path)
        if not fp.is_file():
            return _fail("试档不存在：" + str(fp))
        blob = fp.read_bytes()
        sniff = sniff_magic(blob)
        return _ok(bytes_len=len(blob), sniff=sniff, path=str(fp))
    except Exception as exc:
        return _fail("读试档失败：" + str(exc))


def probe_chain(data: bytes, expect: str | None = None) -> dict[str, Any]:
    """联调：嗅探→帧→解压→归档→校验，逐步累积结果。"""
    trace: list[dict[str, Any]] = []
    for step, fn, args in (
        ("sniff", sniff_magic, (data,)),
        ("frame", parse_frame, (data,)),
        ("inflate", inflate_layer, (data,)),
        ("archive", expand_archive, (data,)),
        ("checksum", checksum_ok, (data, expect)),
    ):
        res = fn(*args)
        trace.append({"step": step, "result": res})
        if res.get("status") == "失败" and step in ("sniff", "frame"):
            break
    return {"trace": trace}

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

# FRM-TRUNC：长度域声明定长但半包到达（帧层未定长，压缩层整笔拒绝）
CODE_FRM_TRUNC = "FRM-TRUNC"
CODE_FRM_BAD_MAGIC = "FRM-BAD-MAGIC"
CODE_FRM_HEADER = "FRM-HEADER"
CODE_FRM_TOO_LARGE = "FRM-TOO-LARGE"
CODE_ZLIB = "ZLIB-DECODE"
CODE_ZLIB_TRUNC = "ZLIB-TRUNC"
CODE_BOMB = "ZIP-BOMB"
CODE_OK = "OK"


def _fail(reason: str, code: str = "CODE-ERROR") -> dict[str, Any]:
    return {"status": "失败", "code": code, "reason": reason}


def _ok(**kw: Any) -> dict[str, Any]:
    out = {"status": "成功", "code": CODE_OK}
    out.update(kw)
    return out


def sniff_magic(data: bytes) -> dict[str, Any]:
    try:
        if not data:
            return _fail("空输入无法嗅探魔数", "EMPTY")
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
        return _fail("未知或损坏魔数：" + head.hex(), CODE_FRM_BAD_MAGIC)
    except Exception as exc:
        return _fail("嗅探异常：" + str(exc), "SNIFF-ERROR")


def parse_frame(data: bytes) -> dict[str, Any]:
    try:
        if len(data) < 8:
            return _fail("截断：长度不足8字节帧头", CODE_FRM_TRUNC)
        if not data.startswith(MAGIC_MF):
            sniff = sniff_magic(data)
            return _fail("非MF01帧：" + str(sniff.get("reason") or sniff.get("magic")), CODE_FRM_BAD_MAGIC)
        payload_len = struct.unpack(">I", data[4:8])[0]
        need = 8 + payload_len
        if len(data) < need:
            return _fail(f"截断：声明负载{payload_len}字节但仅收到{len(data)-8}", CODE_FRM_TRUNC)
        if payload_len > 2_000_000:
            return _fail("帧长过大，拒绝解析", CODE_FRM_TOO_LARGE)
        payload = data[8:need]
        return _ok(payload_len=payload_len, payload_hex=payload[:64].hex(), rest=len(data) - need)
    except struct.error:
        return _fail("帧头长度字段损坏", CODE_FRM_HEADER)
    except Exception as exc:
        return _fail("帧解析异常：" + str(exc), "FRAME-ERROR")


def _bomb_score(blob: bytes) -> int:
    if len(blob) < BOMB_CHUNK * 2:
        return 0
    first = blob[:BOMB_CHUNK]
    reps = 0
    for i in range(0, len(blob) - BOMB_CHUNK, BOMB_CHUNK):
        if blob[i : i + BOMB_CHUNK] == first:
            reps += 1
    return reps


def inflate_layer(data: bytes) -> dict[str, Any]:
    try:
        if not data:
            return _fail("空输入无法解压", "EMPTY")
        if data.startswith(MAGIC_MF):
            inner = parse_frame(data)
            if inner.get("status") != "成功":
                return inner
            body = data[8 : 8 + int(inner["payload_len"])]
            data = body
        try:
            out = zlib.decompress(data)
        except zlib.error as exc:
            return _fail("zlib解压失败：" + str(exc), CODE_ZLIB)
        reps = _bomb_score(out)
        if reps >= BOMB_REPEAT_LIMIT:
            return _fail(f"疑似zip炸弹：重复块{reps}次超阈值{BOMB_REPEAT_LIMIT}", CODE_BOMB)
        ratio = (len(out) / max(len(data), 1)) if data else 0
        return _ok(out_len=len(out), ratio=round(ratio, 3), preview=out[:32].hex())
    except Exception as exc:
        return _fail("解压异常：" + str(exc), "INFLATE-ERROR")


def expand_archive(data: bytes, depth: int = 0) -> dict[str, Any]:
    try:
        if depth > MAX_ARCHIVE_DEPTH:
            return _fail(f"嵌套过深：超过{MAX_ARCHIVE_DEPTH}层", "ARCH-DEPTH")
        if not data:
            return _fail("空归档无法展开", "EMPTY")
        if data.startswith(b"NB"):
            if len(data) < 12:
                return _fail("嵌套头截断", CODE_FRM_TRUNC)
            inner_off = struct.unpack(">I", data[4:8])[0]
            inner_len = struct.unpack(">I", data[8:12])[0]
            if inner_off < 0 or inner_len < 0:
                return _fail("内层偏移为负", "ARCH-OFFSET")
            if inner_off > MAX_INNER_OFFSET:
                return _fail("内层偏移越界", "ARCH-OFFSET")
            end = inner_off + inner_len
            if end > len(data):
                return _fail("内层切片越界出界", "ARCH-RANGE")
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
            return _ok(depth=depth, kind="frame", frame=pf)
        return _fail("不支持的归档形态", "ARCH-KIND")
    except Exception as exc:
        return _fail("归档展开异常：" + str(exc), "ARCH-ERROR")


def checksum_ok(data: bytes, expect: str | None) -> dict[str, Any]:
    try:
        if data is None:
            return _fail("无数据可校验", "EMPTY")
        digest = hashlib.sha256(data).hexdigest()
        if expect:
            exp = expect.strip().lower().replace("sha256:", "")
            if digest != exp:
                return _fail(f"校验不匹配：期望{exp[:16]}…实际{digest[:16]}…", "CHK-MISMATCH")
        return _ok(algo="sha256", digest=digest)
    except Exception as exc:
        return _fail("校验异常：" + str(exc), "CHK-ERROR")


def load_fixture(path: str) -> dict[str, Any]:
    """从试档路径读取字节并做首轮嗅探（供服务层联调）。"""
    try:
        from pathlib import Path

        fp = Path(path)
        if not fp.is_file():
            return _fail("试档不存在：" + str(fp), "FIXTURE-MISSING")
        blob = fp.read_bytes()
        sniff = sniff_magic(blob)
        return _ok(bytes_len=len(blob), sniff=sniff, path=str(fp))
    except Exception as exc:
        return _fail("读试档失败：" + str(exc), "FIXTURE-ERROR")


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


# ---------------------------------------------------------------------------
# FRM-TRUNC 半包重放对照：整包一次性 vs 分块流式，归一化裁决必须等价
# ---------------------------------------------------------------------------

def _verdict_from_decode(out: bytes | None, error_code: str | None, reason: str) -> dict[str, Any]:
    if error_code is not None:
        return {"status": "失败", "code": error_code, "out_hex": "", "reason": reason}
    if out is None:
        return {"status": "失败", "code": "DECODE-EMPTY", "out_hex": "", "reason": reason}
    if _bomb_score(out) >= BOMB_REPEAT_LIMIT:
        return _fail_verdict(CODE_BOMB, f"疑似zip炸弹：重复块超阈值{BOMB_REPEAT_LIMIT}")
    return {"status": "成功", "code": CODE_OK, "out_hex": out.hex(), "out_len": len(out), "reason": reason}


def _fail_verdict(code: str, reason: str) -> dict[str, Any]:
    return {"status": "失败", "code": code, "out_hex": "", "reason": reason}


def decode_whole(data: bytes) -> dict[str, Any]:
    """整包口径：先过帧长度域，定长后一次性 zlib 解压，产出归一化裁决。"""
    pf = parse_frame(data)
    if pf.get("status") != "成功":
        return _fail_verdict(str(pf.get("code") or CODE_FRM_TRUNC), str(pf.get("reason") or "帧解析失败"))
    payload_len = int(pf["payload_len"])
    payload = data[8:8 + payload_len]
    try:
        out = zlib.decompress(payload)
    except zlib.error as exc:
        return _fail_verdict(CODE_ZLIB, "整包zlib解压失败：" + str(exc))
    except Exception as exc:  # pragma: no cover
        return _fail_verdict("INFLATE-ERROR", "整包解压异常：" + str(exc))
    return _verdict_from_decode(out, None, "整包一次性解码成功")


def decode_chunked_stream(data: bytes, split: int = 64) -> dict[str, Any]:
    """半包/分块重放口径：按 split 字节切块逐块到达。

    帧层先按长度域拼齐；头部解析出声明长度后，把已到达的负载切片逐块喂给
    ``zlib.decompressobj`` 增量流式解压。输入结束时若负载未齐 → FRM-TRUNC，
    整笔拒绝且 ``out_hex`` 必须为空（残包不得吐出内层膨胀）。
    """
    try:
        split = max(1, int(split))
    except (TypeError, ValueError):
        split = 64
    chunks = [data[i:i + split] for i in range(0, len(data), split)]
    if not chunks:
        chunks = [b""]

    buf = b""
    declared: int | None = None
    dctx: zlib.decompressobj | None = None
    out_parts: list[bytes] = []
    fed_payload = 0
    inflate_error: str | None = None

    for chunk in chunks:
        buf += chunk
        if declared is None and len(buf) >= 8:
            if not buf.startswith(MAGIC_MF):
                return _fail_verdict(CODE_FRM_BAD_MAGIC, "非MF01帧（分块重放）")
            declared = struct.unpack(">I", buf[4:8])[0]
            if declared > 2_000_000:
                return _fail_verdict(CODE_FRM_TOO_LARGE, "帧长过大，拒绝解析")
            dctx = zlib.decompressobj()
        if declared is not None and dctx is not None:
            avail = max(0, min(len(buf) - 8, declared))
            if avail > fed_payload:
                piece = buf[8 + fed_payload:8 + avail]
                fed_payload = avail
                if inflate_error is None:
                    try:
                        out_parts.append(dctx.decompress(piece))
                    except zlib.error as exc:
                        inflate_error = str(exc)

    received_payload = max(0, len(buf) - 8)
    if declared is None:
        return _fail_verdict(CODE_FRM_TRUNC, "截断：长度不足8字节帧头（分块重放）")
    if received_payload < declared:
        return _fail_verdict(
            CODE_FRM_TRUNC,
            f"截断：声明负载{declared}字节但仅收到{received_payload}（分块重放 split={split}）",
        )
    if inflate_error is not None:
        return _fail_verdict(CODE_ZLIB, "流式zlib解压失败：" + inflate_error)
    try:
        out_parts.append(dctx.flush())  # type: ignore[union-attr]
    except zlib.error as exc:
        return _fail_verdict(CODE_ZLIB, "流式zlib收尾失败：" + str(exc))
    out = b"".join(out_parts)
    if not dctx.eof:  # type: ignore[union-attr]
        return _fail_verdict(CODE_ZLIB_TRUNC, "zlib流未正常结束（负载可能截断）")
    return _verdict_from_decode(out, None, f"分块流式解码成功 split={split}")


def replay_equivalence(data: bytes, split: int = 64) -> dict[str, Any]:
    """整包 vs 半包分块流式对照：状态/机器码/输出十六进制三者一致才算等价。"""
    whole = decode_whole(data)
    half = decode_chunked_stream(data, split)
    equivalent = (
        whole.get("status") == half.get("status")
        and whole.get("code") == half.get("code")
        and whole.get("out_hex") == half.get("out_hex")
    )
    return {
        "equivalent": bool(equivalent),
        "split": int(split) if isinstance(split, int) else split,
        "whole": whole,
        "half": half,
        "compare": {
            "status_match": whole.get("status") == half.get("status"),
            "code_match": whole.get("code") == half.get("code"),
            "out_hex_match": whole.get("out_hex") == half.get("out_hex"),
        },
        "note": "半包重放与整包流式输出归一化对照；FRM-TRUNC 时两侧均整笔拒绝且不吐内层",
    }

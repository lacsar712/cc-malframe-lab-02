# FRM-TRUNC 终端半包重放对照采样

- 采样时间：2026-12-09T00:31:41+08:00
- 内核：`codec_core.decode_whole`（整包） vs `decode_chunked_stream`（分块流式）
- 好帧：40 字节（zlib 负载 32B；明文探针 168B = `malframe-stream-probe`×8）
- 结论：**全部等价 ✅**

## 定点对照

| 采样 | 来源 | split | 整包 status/code | 半包 status/code | 输出hex一致 | 失败侧空输出 | 等价 |
|---|---|---:|---|---|---|---|---|
| good-zlib-frame-split5 | `synthetic: malframe-stream-probe*8 -> zlib -> MF01` | 5 | 成功/OK | 成功/OK | 是 | — | ✅ |
| trunc-4096-sliver-split10 | `synthetic: MF01+I(4096)+b'only-a-sliver'` | 10 | 失败/FRM-TRUNC | 失败/FRM-TRUNC | 是 | 是 | ✅ |
| fixture-truncated-bin | `/workspace/backend/fixtures/truncated.bin` | 8 | 失败/FRM-TRUNC | 失败/FRM-TRUNC | 是 | 是 | ✅ |
| fixture-good-frame-bin | `/workspace/backend/fixtures/good_frame.bin` | 7 | 失败/ZLIB-DECODE | 失败/ZLIB-DECODE | 是 | 是 | ✅ |
| fixture-nested-probe-bin | `/workspace/backend/fixtures/nested_probe.bin` | 11 | 失败/FRM-BAD-MAGIC | 失败/FRM-BAD-MAGIC | 是 | 是 | ✅ |
| good-frame-cut-60pct | `synthetic: good frame cut to 60%` | 4 | 失败/FRM-TRUNC | 失败/FRM-TRUNC | 是 | 是 | ✅ |

## split 扫掠（好帧 split=1..64，含逐字节）

- 全部 64 个切块下 `equivalent=True` 且半包 out_hex == 整包 out_hex：**是 ✅**
- 整包解出明文长度：168 字节；out_hex 长度 336 字符；out_hex 头 `6d616c6672616d652d73747265616d2d70726f62656d616c…`

## 残包切块扫掠（声明4096 / 13字节残片）

| split | 整包 code | 半包 code | 等价 | 半包 out_hex 空 |
|---:|---|---|---|---|
| 1 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 2 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 3 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 5 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 8 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 10 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 16 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 32 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 64 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |
| 128 | FRM-TRUNC | FRM-TRUNC | ✅ | 是 |

## 判据

1. 成功样本：两侧 status=成功、code=OK、`out_hex` 逐字符相同；
2. FRM-TRUNC 样本：两侧 status=失败、code 均为 `FRM-TRUNC`、`out_hex` 均为空（残包不吐内层膨胀）；
3. 任意 split 边界（含逐字节）不改变归一化裁决。

# FRM-TRUNC 五页核账表（真机 HTTP E2E 后快照）

- 生成时间：2026-12-09T00:20:30+08:00
- 服务器：http://127.0.0.1:15010（Waitress threads=8，真实 HTTP）
- 唯一口径：payload_len(长度域声明) vs observed_len(实测收到)；唯一裁决 ledger.frame_verdict
- 对账结论：ok=**True**，tears=**0**，隔离残行=2

## 第 1 页 · 帧列表（/frames.html ← /api/ledger/board + /api/frames）

| 帧单号 | 样本 | 帧册状态 | 声明/实测 | 裁决态 | 截断 | 锁码 | 挂靠边 | 正式bound |
|---|---|---|---|---|---|---|---|---|
| FRM-01 | SMP-DRAFT | 正式 | 18/20 | 定长完整 | 否 | — | INF-01 | 是 |
| FRM-TRUNC | SMP-TRUNC | 截断 | 999/0（缺999） | 截断 | 是 | FRM-TRUNC | — | 否 |
| FRM-OK | SMP-FRMOK | 正式 | 32/32 | 定长完整 | 否 | — | INF-OK | 是 |
| FRM-WEB-RACE-002030-659 | SMP-WEB-RACE | 正式 | 18/18 | 定长完整 | 否 | — | INF-HTTP-A-46830735 | 是 |

## 第 2 页 · 解压详情（/inflate.html ← /api/inflate 富化行）

| 解压单号 | 帧 | 作业状态 | 帧截断 | 锁码 | 边态 | torn | 账性 | 可晋升 |
|---|---|---|---|---|---|---|---|---|
| INF-01 | FRM-01 | 正式 | 否 | — | bound | False | 正式 | 否 |
| INF-TRUNC | FRM-TRUNC | 正式 | 是 | FRM-TRUNC | 无边 | False | 影子 | 否 |
| INF-SHADOW | FRM-TRUNC | 试解 | 是 | FRM-TRUNC | 无边 | False | 影子 | 否 |
| INF-OK | FRM-OK | 正式 | 否 | — | bound | False | 正式 | 否 |
| INF-HTTP-A-46830735 | FRM-WEB-RACE-002030-659 | 正式 | 否 | — | bound | False | 正式 | 否 |

HTTP 拒因复核：
- `POST /api/frames/decompress {FRM-TRUNC}` → 400 `lock_code=FRM-TRUNC`，整笔拒绝、主行不增；
- `POST /api/inflate/run {FRM-TRUNC}` → 400 同锁；
- `POST /api/inflate/<INF-SHADOW-id>/status 正式` → 400，状态保持 `试解`；
- `INF-01`（seed 影子，定长帧 FRM-01）同端点晋升 → 200，joint 末行 `INF-01/bound/edge_torn=False`；
- observer 角色写 → 403。

### 真实 HTTP 双路径并发争用
| 路径 | job_no | HTTP | lock_code | 赢家 |
|---|---|---|---|---|
| frame-book | INF-HTTP-A-46830735 | 200 | — | INF-HTTP-A-46830735 |
| inflate-detail | INF-HTTP-B-46830735 | 409 | FRAME-CLAIM | — |

竞用帧 `FRM-WEB-RACE-002030-659`：赢家=['frame-book']，输家=[(409, 'FRAME-CLAIM')]；该帧 inflate_job 恰 1 行、edge 恰 1 条 bound。

## 第 3 页 · 归档队列（/archives.html ← /api/archives 富化行）

| 归档单 | 解压键 | 帧 | 队列状态 | expandable | 裁决态 | 锁/阻码 | 原因摘录 |
|---|---|---|---|---|---|---|---|
| ARC-01 | INF-01 | FRM-01 | 待展 | True | 可展开齐套 | — |  |
| ARC-FAKE | INF-TRUNC | FRM-TRUNC | 待展 | False | 截断锁定 | FRM-TRUNC | FRM-TRUNC 截断锁：帧 FRM-TRUNC 长度域声明负载 999 字节，实测仅收到 0 字节（缺 999 字节 |
| ARC-OK | INF-OK | FRM-OK | 待展 | True | 可展开齐套 | — |  |

- `ARC-FAKE`：`expandable is False`、`lock_code=FRM-TRUNC`、lock_reason 非空（失败测乙收口，假绿已除）；
- `ARC-01`：INF-01 晋升前为 `SHADOW-JOB/影子待正式`，晋升后同读模型自动转 `可展开齐套`；
- `ARC-OK`：装配即 `expandable=True`；`expand-card` 端点 action_allowed=true 并执行 codec 探针；
- `expand-card ARC-FAKE`：action_allowed=false，回带 FRM-TRUNC 锁因。

## 第 4 页 · 校验详情（/checksums.html ← /api/checksums）

- 新写入 `CHK-FRMTRUNC` → arc `ARC-OK`，algo=sha256，expect=got=`771caa12dd4bd76fa9eaf8085a70350691483698ce1116908b3b34f02149152b`（168B 探针明文摘要），状态 `核验通过`；
- 本次审计修复 `checksums_svc.create_item` 漏写 NOT NULL 列 `expect_hex` 的既有缺陷（表单提交原本会 500），并以 HTTP POST 回归通过；
- codec checksum 探针 `POST /api/codec/checksum` 对探针明文计算摘要与期望一致；seed `CHK-01→ARC-01` 保留待验。

## 第 5 页 · 对抗报告（/reports.html ← /api/reports）

- 新落账 `RPT-FRMTRUNC-01` → `CHK-FRMTRUNC`，score=100，verdict 记录红证→修复→测试→重放→并发全链结论；
- seed `RPT-01→CHK-01`（88 分/部分通过/草稿）保留，形成修复前后对照。

## 对账计数（最终）

```json
{
  "frames": 4,
  "truncated_frames": 1,
  "fixed_frames": 3,
  "inflate_jobs": 5,
  "formal_jobs": 4,
  "bound_edges": 3,
  "frame_claims": 3,
  "archives": 3,
  "expandable_archives": 2,
  "locked_archives": 1,
  "shadow_jobs": 2,
  "tears": 0,
  "quarantined": 2
}
```

## 隔离清单（只锁不删）

- `INF-TRUNC`（TRUNC-FRAME-JOB-LOCKED @ FRM-TRUNC，状态 正式）：截断帧 FRM-TRUNC 上的解压条 INF-TRUNC（状态=正式）已被同锁隔离：不可新建正式写口、不可晋升正式、归档卡不可展开
- `INF-SHADOW`（TRUNC-FRAME-JOB-LOCKED @ FRM-TRUNC，状态 试解）：截断帧 FRM-TRUNC 上的解压条 INF-SHADOW（状态=试解）已被同锁隔离：不可新建正式写口、不可晋升正式、归档卡不可展开

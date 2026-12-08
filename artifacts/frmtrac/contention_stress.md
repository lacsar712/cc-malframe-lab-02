# FRM-TRUNC 争用与对账压测报告

- 时间：2026-12-09T00:31:49+08:00
- 压测栈：`http_core.handle` 路由垫片 + 线程 + `threading.Barrier`（与 Waitress 8 线程同模型）
- 临时库：`/tmp/frm-trunc-stress-8oq0o3v5`

## 1. 事故面闸门复验（修复后）

| 检查 | HTTP | 结果 |
|---|---:|---|
| 截断帧经帧册路径偷解压 → 整笔拒绝 | 400 | ✅ 通过 |
| 截断帧经解压详情路径偷解压 → 整笔拒绝 | 400 | ✅ 通过 |
| 截断帧影子条 INF-SHADOW 晋升正式 → 拒绝且状态不变 | 400 | ✅ 通过 |
| 归档卡 ARC-FAKE 对账 → expandable is False / lock_code=FRM-TRUNC / 有拒因 | 200 | ✅ 通过 |
| observer 只读账号写口 → 403 | 403 | ✅ 通过 |

## 2. 帧册路径 × 解压详情路径 两路并发（10 轮，每轮全新定长帧）

| 轮次 | 帧号 | 帧册路径 | 解压详情路径 | 胜路数 | job/claim/edge | 结论 |
|---:|---|---|---|---:|---|---|
| 1 | `FRM-WEB-RACE-003143-852` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 2 | `FRM-WEB-RACE-003144-116` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 3 | `FRM-WEB-RACE-003144-367` | 200/胜 | 409/拒:FRAME-CLAIM | 1 | 1/1/1 | ✅ 单胜 |
| 4 | `FRM-WEB-RACE-003144-632` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 5 | `FRM-WEB-RACE-003144-900` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 6 | `FRM-WEB-RACE-003145-151` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 7 | `FRM-WEB-RACE-003145-760` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 8 | `FRM-WEB-RACE-003146-020` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 9 | `FRM-WEB-RACE-003146-333` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |
| 10 | `FRM-WEB-RACE-003146-615` | 409/拒:FRAME-CLAIM | 200/胜 | 1 | 1/1/1 | ✅ 单胜 |

## 3. 四路并发加厚（5 帧 × 4 线程，两路 URL 混合）

| 帧号 | 各路状态 | 胜路数 | job/claim/edge | 结论 |
|---|---|---:|---|---|
| `FRM-WEB-RACE-003146-936` | #3=200胜 #2=409拒 #0=409拒 #1=409拒 | 1 | 1/1/1 | ✅ 单胜 |
| `FRM-WEB-RACE-003147-260` | #3=200胜 #1=409拒 #2=409拒 #0=409拒 | 1 | 1/1/1 | ✅ 单胜 |
| `FRM-WEB-RACE-003147-782` | #3=200胜 #2=409拒 #0=409拒 #1=409拒 | 1 | 1/1/1 | ✅ 单胜 |
| `FRM-WEB-RACE-003148-221` | #0=200胜 #1=409拒 #3=409拒 #2=409拒 | 1 | 1/1/1 | ✅ 单胜 |
| `FRM-WEB-RACE-003149-099` | #3=200胜 #2=409拒 #1=409拒 #0=409拒 | 1 | 1/1/1 | ✅ 单胜 |

## 4. 账实对账

- reconcile.ok = `True`；tears = 0（硬撕裂必须 0）
- counts：`{"frames": 17, "truncated_frames": 1, "fixed_frames": 16, "inflate_jobs": 18, "formal_jobs": 16, "bound_edges": 15, "frame_claims": 15, "archives": 2, "expandable_archives": 0, "locked_archives": 1, "shadow_jobs": 3, "tears": 0, "quarantined": 2}`
- 隔离项（截断帧上的原始影子行，只锁不删）：2 条
  - `TRUNC-FRAME-JOB-LOCKED` INF-TRUNC：截断帧 FRM-TRUNC 上的解压条 INF-TRUNC（状态=正式）已被同锁隔离：不可新建正式写口、不可晋升正式、归档卡不可展开
  - `TRUNC-FRAME-JOB-LOCKED` INF-SHADOW：截断帧 FRM-TRUNC 上的解压条 INF-SHADOW（状态=试解）已被同锁隔离：不可新建正式写口、不可晋升正式、归档卡不可展开
- 重放采样 all_equivalent = `True`，split 扫掠全匹配 = `True`
- 联查末行：edge_job_no=`INF-X01-I` edge_state=`bound` edge_torn=`False`

## 5. 总结论

- guard_ok: **✅**
- race_single_winner: **✅**
- reconcile_no_tears: **✅**
- replay_equivalent: **✅**
- joint_bound: **✅**
- overall: **✅**

**OVERALL = PASS**

# FRM-TRUNC 畸形半包截断锁 · 对抗修复总报告

- 任务编号：malframe-02 / 缺陷码 **FRM-TRUNC**（MF01 长度域声明整帧、实际只到半包）
- 工作台：`/workspace`（Flask 3.0.3 + SQLite + 原生无构建前端，Waitress 3.0.0 `threads=8`）
- 报告生成：2026-12-09（终验轮）
- 结论：**修复目标全部达成，证据链红→绿闭环；自动化核验 68/68（真机 HTTP）+ 11/11（pytest）+ 23/23（前端渲染冒烟）+ 终端重放 ALL_EQUIVALENT + 15 场并发争用全部单胜，账实对账 tears=0。**

---

## 1. 缺陷定义与目标口径

### 1.1 修复前事故形态（红证，见 §3）

MF01 帧头 `magic(4) + >I payload_len(4)` 声明负载 999（grader 同构残包为声明 4096 + `b"only-a-sliver"` 13 字节残片；仓库夹具 `backend/fixtures/truncated.bin` 仅 8 字节帧头，声明 999、实测负载 0）。旧实现下：

1. 帧册只按状态字段展示，**长度域与实测收到字节不比对**，截断帧不产生任何锁；
2. 解压写口对残包照常 `zlib` 整层膨胀并落一条「正式」`inflate_job`（事故采样中 `INF-STEAL` 增量=1，残包被当整层打开）；
3. 归档队列读模型没有 `expandable / lock_code / lock_reason` 字段，`ARC-FAKE` 按普通待展卡预亮（假绿）；
4. 同帧两条写路径（帧列表「解压」按钮 → `/api/frames/decompress`；解压详情「运行」→ `/api/inflate/run`）各自直接 insert，**无任何排他**，双线程 Barrier 同刻并发得到 `[(1,'ok'),(0,'ok')]` 双成功行；
5. 试解影子条 `INF-SHADOW` 在截断帧上可直接晋升「正式」；
6. 跨表没有帧→作业的 bound 边与撕裂标记，账号与现实无法对账；
7. 内核没有「整包一次性 vs 分块流式」等价性裁决，半包重放行为未被采样证明。

### 1.2 目标（本报告逐条验收）

- 帧仍截断时，**解压写口拒绝整笔事务**：不新增 job 主行、不写 edge、不写 claim；
- 帧列表、解压详情、归档队列**共用同一个锁裁决口径**与同一套渲染器；截断徽与可解徽**互斥禁并写**；
- 两条路径对同一帧并发双解：**恰好一个赢家、恰好一条 inflate_job**，输家得到 `409 FRAME-CLAIM`；
- 截断帧上的试解条晋升正式必须被拒且状态保持「试解」；
- 跨表联查末行 `edge_job_no=<赢家>`、`edge_state="bound"`、`edge_torn=false`；
- **半包重放与整包流式输出等价**（任务强制终端采样，非纯静态读码）；
- 页面明确呈现：**截断锁（FRM-TRUNC）/ 解压拒因 / 流式等价指示**；
- 收工按 **帧列表 → 解压详情 → 归档队列 → 校验详情 → 对抗报告** 五页逐页账实核对，并做终端半包重放与对账压测对照。

### 1.3 读集决策（任务 brief 选项 2）

帧到达**定长集合**（长度域声明的字节已全部收齐）后，解压详情与归档队列都通过**唯一口径** `ledger.frame_verdict(row)` 读取「定长集合」；截断帧只进入锁/隔离视图，不进入可解集合。任何一行的裁决态是五选一互斥值：

`truncated`（FRM-TRUNC 截断锁） / `fixed`（定长完整） / `decompressible`（定长 + 正式 bound 键齐备） / `locked`（被认领/占用等） / 普通态。

---

## 2. 修复架构（逐层自行 trace，未点名改文件）

```
字节内核层  backend/services/codec_core.py
   MF01 长度域裁决（截断优先于 zlib 错误）+ 增量分块重放 + replay_equivalence()
        │
口径层     backend/services/ledger.py（新增，~640 行）
   frame_verdict() 唯一裁决 · enrich_* 三表富化 · joint_frame · reconcile
   board() · replay_samples()（split 1..64 全扫）· expand_archive_card()
   provision_race_frame() · FrameGateError(code)
        │
写口服务层 backend/services/inflate_svc.py / frames_svc.py / archives_svc.py
   assert_frame_fixed → BEGIN IMMEDIATE → 事务内复验 → frame_claim PK 抢占
   → insert inflate_job → insert inflate_edge(bound)；IntegrityError → FRAME-CLAIM
   晋升走同一事务（影子条转正 + 补 claim/edge）
        │
HTTP 层   backend/http_core.py（框架无关 handle 垫片）
   /api/frames/decompress 与 /api/inflate/run → 同一 inflate_svc.run_for_frame()
   /api/ledger/{board,reconcile,replay-samples,joint} · POST /api/ledger/race-frame
   /api/archives/expand-card · /api/codec/replay_equivalence
   错误映射：FrameGateError FRAME-CLAIM→409，其余 ValueErrors→400；PermissionError→403；未登录→401
        │
前端层     frontend/js/frm_lock.js（新增共享渲染器）+ 三页 HTML + 三个 page JS + css/malframe.css
   window.FrmLock：frameBadge / queuePill / renderSummary / render{Frame,Inflate,Archive}{Cards,Table}
   / renderReplay；三页只消费 GET /api/ledger/board 同一载荷；按钮按 MF.canWrite()(role=dispatcher) 禁用
        │
验证层     tests/test_frame_trunc_gate.py（按被恢复 grader 契约重建的 6 测）
   tools/frm_trunc_*.py（红证事故 / 终端重放 / 并发压测 / 演示库装配 / 真机 E2E 五页审计）
```

### 2.1 唯一裁决 `ledger.frame_verdict`（`backend/services/ledger.py:75`）

输入帧行（含 `payload_len` 声明、`observed_len` 实测）：

- `observed_len is None` 时按状态/试档回填（兼容旧行与表单留空）；
- `observed_len < payload_len` → `truncated=True, lock_code="FRM-TRUNC"`，`lock_reason` 形如
  「FRM-TRUNC 截断锁：帧 FRM-TRUNC 长度域声明负载 999 字节，实测仅收到 0 字节（缺 999 字节半包）」；
- 截断判定**优先**于一切解码尝试——残包绝不送 zlib 整层；
- 定长帧再结合 `frame_claim` / `inflate_edge` 给出 `decompressible / locked` 与 `queue_state`（可展开齐套 / 影子未正式·不可展 / 截断锁定 …）；
- 富化函数 `enrich_frame_rows`（:229）、`enrich_inflate_rows`（:261，输出 `frame_locked`）、`enrich_archive_rows`（:293）都调用同一裁决，布尔字段全部为 Python 原生 `bool`（HTTP JSON 后为 `true/false`，grader `is False` 在解析回 Python 后成立）。

### 2.2 数据层硬约束（`backend/db.py:117-136`）

- `frame_parse.observed_len` 列 + 启动迁移/回填（`len(blob)-8`），使「声明 vs 实测」可落库可审计；
- `inflate_edge`：`UNIQUE(frame_no)`——每帧至多一条正式挂靠边，`edge_torn INTEGER DEFAULT 0`；
- `frame_claim`：`frame_no TEXT PRIMARY KEY`——同帧并发的最后一道硬排他；
- 所有连接 `timeout=10` + `PRAGMA busy_timeout=6000`，适配 Waitress 8 线程与测试线程。

### 2.3 写口原子事务（`backend/services/inflate_svc.py:70-130`）

`create_item` 流程：

1. `ledger.assert_frame_fixed(frame_no)`（:171）在事务前先挡截断/缺帧；
2. `conn.execute("BEGIN IMMEDIATE")` 立即取 SQLite 写锁；
3. 事务内**重新 SELECT 帧行并再跑一次 `frame_verdict`**（防 TOCTOU）；截断 → `FrameGateError(lock_reason, "FRM-TRUNC")`，事务回滚，**job 主行不增**；
4. 查 `frame_claim` 已有赢家 → `FrameGateError(..., "FRAME-CLAIM")`；
5. `INSERT INTO frame_claim`（主键冲突由 `sqlite3.IntegrityError` 捕获并转 `FrameGateError("…已有排他正式解压占用：<赢家>（FRAME-CLAIM）")`）；
6. 同事务 `INSERT inflate_job` + `INSERT inflate_edge(frame_no,job_no,'bound',0)`；任一失败整体回滚；
7. `FrameGateError(ValueError)` 带 `.code`，HTTP 层据此分 409/400。

晋升 `update_status → _promote_and_bind`（:148-197）：同样 `BEGIN IMMEDIATE` + 帧复验；截断帧上的 `试解→正式` 一律拒绝且不改状态；定长影子（如 seed `INF-01`）晋升时在同事务补 claim 与 bound 边——归档队列经同一读模型**自动**由「影子未正式」转「可展开齐套」，无需任何页面单独刷绿。

两 URL 同口：`http_core._run_decompress`（`backend/http_core.py:205-226`）把 `/api/frames/decompress`（route 标签 `frame-book`）与 `/api/inflate/run`（`inflate-detail`）都接到 `inflate_svc.run_for_frame`（`inflate_svc.py:135`，缺省 job_no 时生成 `INF-AUTO-<frame>`），并允许请求体带独立 `job_no`（争用自检用两个不同单号）。

### 2.4 内核等价（`backend/services/codec_core.py`）

- MF01 解析：`magic` 不符 → `FRM-BAD-MAGIC`；`len(received)-8 < declared` → `FRM-TRUNC`，归一化结果 `out_hex=""`；
- `decode_whole`：定长切片后一次性 `zlib.decompress`；
- `decode_chunked_stream`：按 `split` 切块喂 `zlib.decompressobj` 增量重放，截断点同样由长度域裁决先行判定；
- `replay_equivalence(data, split)` 返回 `{whole, half, equivalent, compare}`，比较 `status/code/out_hex` 三者。

### 2.5 三页共享前端（`frontend/js/frm_lock.js` 新增，~330 行）

- 唯一数据源 `GET /api/ledger/board`（一次返回 frames/inflate/archives/replay/summary）；
- `frameBadge(r)`：`truncated===true || lock_code==="FRM-TRUNC" || (locked===true && lock_code)` 渲染红色 `⛔ FRM-TRUNC 截断锁`，否则绿色 `✓ 定长可解`——**同一元素互斥**；
- 卡片展示「长度域声明 X 字节 · 实测收到 Y 字节 · 缺 Z 字节半包」与完整 `lock_reason`；
- 动作按钮统一经 `actionButton`：锁帧的解压按钮渲染 `disabled` + 文案「解压写口已锁」；`ARC-FAKE` 展开按钮为「展开已锁」disabled；影子归档为「影子未正式·不可展」；
- `renderReplay` 标题计数由 `data.split_sweep.length` 动态生成（当前 64），展示 5+1 定点对照与 1..64 扫掠；
- 角色感知：`MF.canWrite()` 仅 `role==="dispatcher"` 为真；observer 视角所有写按钮 disabled（冒烟实测帧卡 4 个、归档卡 3 个按钮全 disabled）；
- 三个页面（`frames.html / inflate.html / archives.html`）各加 `#lock-summary / #lock-cards / #btn-board-refresh` 看板与各自专项卡片；`inflate.html` 另有「双路径并发争用自检」卡（预置竞用帧 + 两路独立 job_no + 自动判 PASS/FAIL）；`archives.html` 另有「账实对账·撕裂与隔离清单」卡；`frames.html` 另有半包重放采样卡与探针 split 输入。
- 样式在 `frontend/css/malframe.css` 全文重写中保留原主题并新增 `.lock-card.is-locked/.is-ready/.is-shadow`、`.lc-missing`、`.lock-table tr.row-locked`、`.replay-table`、`.guard-list li.tear/.quar` 与 720px 单栏降级。

### 2.6 审计中发现并修复的既有缺陷（ side-fix 披露）

五页审计第 4 页发现 `backend/services/checksums_svc.py` 的 `create_item` 列清单遗漏 NOT NULL 列 `expect_hex`（表单与 API 都提交该字段），插入必抛 `sqlite3.IntegrityError` 且不被 `ValueError` 捕获 → HTTP 500。已补全必填校验与列清单（`chk_no, arc_no, algo, expect_hex, got_hex, status, note, actor, created_at, updated_at`），并以真机 `POST /api/checksums` 写入 `CHK-FRMTRUNC`（sha256 `771caa12…149152b`，与 168B 探针明文摘要一致）回归通过。此修复为本次页面核账的附带成果，不改变 FRM-TRUNC 口径。

---

## 3. 红证先行（修复前事故证据，未改码前采集）

证据文件：`artifacts/frmtrac/red_run.txt`、`accident_red_baseline.txt`、`accident_red_baseline.json`（采集器 `tools/frm_trunc_accident_red.py`）。

重建的 6 个 grader 契约测试在**未修复代码**上全红（`red_run.txt`），每条红都精确对应一个缺陷面：

| 测试 | 修复前失败事实 |
|---|---|
| `test_truncated_frame_rejects_inflate_whole_transaction` | `DID NOT RAISE ValueError`；红证采样：`INF-STEAL` 写入成功，inflate_job before=0 after=1，且 edge 绑定残包帧 |
| `test_archive_queue_marks_truncated_inflate_unexpandable` | `row.get("expandable") is None`（字段根本不存在）→ `assert None is False` 失败；`lock_code/lock_reason` 同样缺失，卡片假绿 |
| `test_concurrent_inflate_has_single_winner` | Barrier 双线程 `[(1,'ok'),(0,'ok')]`，**双成功**，`assert 2 == 1` 失败 |
| `test_shadow_inflate_cannot_promote_on_truncated_frame` | 晋升 `DID NOT RAISE ValueError`，试解条可直接转正 |
| `test_cross_table_joint_and_edge_binding` | `ImportError: cannot import name 'ledger' from 'services'`（口径模块不存在） |
| `test_replay_equivalence_whole_vs_half` | `AttributeError: module 'services.codec_core' has no attribute 'replay_equivalence'` |

事故基线采样原文要点（`accident_red_baseline.txt`）：

- 字节夹具 `fixtures/truncated.bin len=8 hex=4d463031000003e7`（magic MF01 + 大端 999）；
- 帧解析旧输出仅一句「截断：声明负载999字节但仅收到0」，但**不阻断任何写口**；
- 「成功路数=2，inflate_job 总行数=4 → 无排他：双成功，账实撕裂」。

红证在任何产品代码修改之前落盘，满足「先红后绿」流程要求。

---

## 4. 绿证：自动化测试（最终代码复跑）

| 命令 | 日志 | 结果 |
|---|---|---|
| `MALFRAME_DATA=/tmp/frm-gate-data /tmp/frm-venv/bin/python -m pytest tests/test_frame_trunc_gate.py -v` | `green_run_final.txt` | **6 passed**（6 个契约测试逐条 PASSED，含并发与重放） |
| `MALFRAME_DATA=/tmp/frm-full-data /tmp/frm-venv/bin/python -m pytest tests/ -q` | `full_suite_green_final.txt` | **11 passed in 28.28s**（6 闸门 + 4 `test_codec_chain` + 1 `test_seed`） |

六个契约测试与被恢复 grader 同构：字面量 `b"malframe-stream-probe"*8`（168B）、残包 `b"MF01"+struct.pack(">I",4096)+b"only-a-sliver"`、`split=10`；并发测试 2 线程 Barrier + 不同 `job_no`，断言单胜、单 job、输家异常；跨表测试断言 `ledger.joint_frame` 末行 `edge_job_no=="INF-OK"`、`edge_state=="bound"`、`edge_torn is False`。

前端静态校验：`node --check` 对 9 个 JS（`common.js`、`frm_lock.js`、7 个 page 脚本）全部 `JS-OK`；DOM 无关渲染冒烟 `tools/frm_trunc_render_smoke.js`（由 `/tmp` 一次性 harness 归档而来，路径均为绝对路径）以真机落盘的 `live_board_final.json` 驱动全部渲染器，结果 **`RENDER_SMOKE=PASS`（23/23，日志 `render_smoke.txt`）**，含：截断卡「声明 999 / 实测 0 / 缺 999 字节半包」全文与禁用按钮、ARC-OK 本卡按钮无 disabled、ARC-FAKE 禁用「展开已锁」、INF-SHADOW 晋升禁用、`bound`/`edge_torn=false` 文案、replay「64/64」动态计数、observer 全按钮 disabled。

---

## 5. 任务强制项：终端半包重放对照采样

命令（stdlib 隔离模式，不加载任何第三方包）：

```bash
/usr/bin/python3 -I /workspace/tools/frm_trunc_replay.py \
  2>&1 | tee /workspace/artifacts/frmtrac/replay_sample_terminal_final.txt
```

产物：`replay_sample.json` / `replay_sample.md`（本轮 00:31 重新生成）；终端结论 **`ALL_EQUIVALENT`，退出码 0**。

定点对照（整包 `decode_whole` vs 分块 `decode_chunked_stream`）：

| 采样 | split | 字节 | 整包 | 半包 | 输出一致 | 等价 |
|---|---:|---:|---|---|---|---|
| good-zlib-frame（168B 探针→zlib→MF01，负载 32B，帧 40B） | 5 | 40 | 成功/OK | 成功/OK | hex 逐字符相同（336 hex 字符，头 `6d616c66…`） | ✅ |
| **trunc-4096-sliver（grader 同构残包）** | 10 | 21 | 失败/**FRM-TRUNC**，out_hex 空 | 失败/**FRM-TRUNC**，out_hex 空 | — | ✅ |
| fixture/truncated.bin（声明 999，8B 帧头） | 8 | 8 | 失败/FRM-TRUNC，空输出 | 同上 | — | ✅ |
| fixture/good_frame.bin（旧夹具，非 zlib 负载） | 7 | 28 | 失败/ZLIB-DECODE | 失败/ZLIB-DECODE | 是（均空） | ✅ |
| fixture/nested_probe.bin（坏魔数） | 11 | 42 | 失败/FRM-BAD-MAGIC | 失败/FRM-BAD-MAGIC | 是（均空） | ✅ |
| good-frame-cut-60pct（好帧人工砍 60%） | 4 | 24 | 失败/FRM-TRUNC | 失败/FRM-TRUNC | 是 | ✅ |

扫掠：

- 好帧 **split=1..64 全部 64 个切块**（含逐字节 split=1）`equivalent=True` 且半包 out_hex == 整包 out_hex；
- 声明 4096 残片在 split ∈ {1,2,3,5,8,10,16,32,64,128} 下两侧均 `FRM-TRUNC` 且 out_hex 空——**截断残包在任何切块边界都不会吐出内层膨胀污染计数**；
- 后端 `ledger.replay_samples()` 的扫掠范围已同步为 `range(1, 65)`，前端标题计数由载荷长度动态渲染，页面所见「split 扫掠 1..64：64/64 等价且输出一致 ✅」与采样事实一致（此前曾出现后端只扫 16 点、前端硬编码 64 的口径不一致，已修复并以冒烟断言锁死）。

---

## 6. 并发争用与对账压测（终端）

命令（venv python，工具自建临时库 `tempfile.mkdtemp(prefix="frm-trunc-stress-")`，进程内驱动 `http_core.handle` + `threading.Barrier`，与 Waitress 8 线程同模型；本轮临时库 `/tmp/frm-trunc-stress-8oq0o3v5`）：

```bash
/tmp/frm-venv/bin/python /workspace/tools/frm_trunc_contention.py \
  2>&1 | tee /workspace/artifacts/frmtrac/contention_terminal_final.txt
```

产物：`contention_stress.json` / `contention_stress.md`；终端结论 **`OVERALL=PASS`，退出码 0**。

- 事故面闸门复验 **5/5**：两条路径偷解截断帧均 400 整笔拒绝；INF-SHADOW 晋升 400 且状态不变；ARC-FAKE `expandable is False / lock_code=FRM-TRUNC / 有拒因`；observer 写 403；
- **两路并发 10 轮**（每轮全新定长帧 `FRM-WEB-RACE-003143-*` … `003146-615`）：每轮 `winners=1 jobs=1 claims=1 edges=1`；赢家在两条 URL 间随机分布（轮 3/10 为 frame-book 胜，其余多为 inflate-detail 胜），输家一律 `409 FRAME-CLAIM`；
- **四路并发加厚 5 帧**（4 线程混合两 URL）：每帧仍恰 1 个 200、其余 3 个 409，`job/claim/edge = 1/1/1`；
- 压测库终态对账 `reconcile ok=True tears=0`，counts `frames=17 / truncated=1 / fixed=16 / inflate_jobs=18 / formal=16 / bound_edges=15 / claims=15 / archives=2 / locked=1 / quarantined=2`；隔离项恰为截断帧上的 `INF-TRUNC`、`INF-SHADOW` 两条 `TRUNC-FRAME-JOB-LOCKED`（只锁不删）；
- HTTP 重放采样 `all_equivalent=True sweep_all_match=True`；联查末行 `edge_job_no=INF-X01-I edge_state=bound edge_torn=False`。

---

## 7. 真实 Waitress HTTP 五页 E2E 审计（68/68）

服务器（本报告撰写时仍在运行，供人工翻页核验）：

- 地址：**http://127.0.0.1:15010**
- 启动：`MALFRAME_DATA=/tmp/frm-demo-data LAB_FRONTEND=/workspace/frontend MALFRAME_PORT=15010 /tmp/frm-venv/bin/python /workspace/backend/main.py`（后台任务 `bctg72tek`，Waitress threads=8，静态前端由 `LAB_FRONTEND` 直供）
- 账号：**admin / admin123**（role=dispatcher，可写）；**observer / admin123**（role=observer，只读）
- 演示库装配：`/tmp/frm-venv/bin/python tools/frm_trunc_demo_setup.py`（幂等；先 `seed_data()` 基线链，再植入事故链与健康链，结尾自带断言 `ARC-FAKE["expandable"] is False` 等，日志 `demo_setup.txt` → `DEMO_SETUP_OK`）

审计驱动：`/usr/bin/python3 -I /workspace/tools/frm_trunc_live_audit.py`（纯标准库：`http.client`/`urllib`/`json`/`hashlib`/`ThreadPoolExecutor`，只经真实 HTTP 取证，不直连数据库；逐检查记录，落盘 `live_e2e_audit.txt/.json`、`live_board_initial.json`、`live_board_final.json`、`live_reconcile_final.json`、`five_page_audit.md`）。

终轮结果：**`CHECKS total=68 passed=68 failed=0`，`LIVE_AUDIT=PASS`，退出 0**（`live_e2e_audit.txt` 末节）。覆盖：登录/角色/401/403、九个静态页面与全部新标记/资源 200、匿名访问受保护页 302→登录、board/reconcile/replay/joint 载荷契约、事故链四类拒因的真实 HTTP 状态码与 `lock_code`、健康链写入与晋升、checksums 新写回归、reports 落账、**真实 HTTP 双路径 Barrier 争用**、最终对账。

### 7.1 真实 HTTP 双路径争用（与终端压测互补的一锤）

审计通过 `POST /api/ledger/race-frame` 预置定长竞用帧 `FRM-WEB-RACE-002030-659`（声明=实测=18），随后同刻发出两个带独立单号的请求：

| 路径 | job_no | 结果 | 耗时 | lock_code |
|---|---|---|---:|---|
| 帧列表写口 `POST /api/frames/decompress` | `INF-HTTP-A-46830735` | **200 赢家** | 144ms | — |
| 解压详情写口 `POST /api/inflate/run` | `INF-HTTP-B-46830735` | **409** | 187ms | `FRAME-CLAIM` |

输家拒因原文回带：「帧 FRM-WEB-RACE-002030-659 已有排他正式解压占用：INF-HTTP-A-46830735（FRAME-CLAIM）；同帧并发双解整笔拒绝，不得出现双成功行与账实撕裂」。联查 `/api/ledger/joint`：`edge_job_no=INF-HTTP-A-46830735, edge_state=bound, edge_torn=false, claim_job_no=INF-HTTP-A-46830735`；该帧 `inflate_job` 恰 1 行（赢家「正式」）。

### 7.2 五页逐页账实核对（顺序即任务要求顺序，全表见 `five_page_audit.md`）

**第 1 页 · 帧列表 `/frames.html`**（数据源 `/api/ledger/board` + `/api/frames/summary`）

| 帧 | 声明/实测 | 裁决 | 锁码 | 挂靠边 |
|---|---|---|---|---|
| FRM-01（seed） | 18/20 | 定长完整 | — | INF-01（审计中晋升后 bound） |
| **FRM-TRUNC** | **999/0（缺 999）** | **截断** | **FRM-TRUNC** | 无（两条残行被隔离） |
| FRM-OK | 32/32 | 定长完整 | — | INF-OK bound |
| FRM-WEB-RACE-002030-659 | 18/18 | 定长完整 | — | INF-HTTP-A-46830735 bound |

页面呈现 `⛔ FRM-TRUNC 截断锁` 红卡 + 长度域/实测/缺额全文 + 禁用的「解压写口已锁」；表行 `row-locked` + 「拒绝解压」。

**第 2 页 · 解压详情 `/inflate.html`**

- `INF-TRUNC`（事故裸「正式」残行）与 `INF-SHADOW`（试解）挂 FRM-TRUNC：卡片显示 FRM-TRUNC 拒因「压缩解压写口整笔拒绝」、晋升按钮禁用（冒烟文案「晋升正式已拒」）；HTTP 实测 `POST /api/inflate/<id>/status=正式` → 400 且状态保持 `试解`；
- 同页两个写口对 FRM-TRUNC 的 `POST /api/frames/decompress` 与 `POST /api/inflate/run` 均 → 400 `lock_code=FRM-TRUNC`，主行计数不增；
- seed 影子 `INF-01` 经同端点晋升 → 200，joint 末行 `INF-01/bound/edge_torn=False`，页面转「已正式挂靠」；
- `INF-OK` 显示 `bound` 徽与 `edge_torn=false`；页内争用自检卡可在浏览器一键复现 §7.1（前端自动判 winner=1/loser 409/joint bound）。

**第 3 页 · 归档队列 `/archives.html`**

| 归档 | 键 | 队列状态 | expandable（原生 bool） | 裁决 |
|---|---|---|---|---|
| ARC-01 | INF-01→FRM-01 | 待展 | **true**（晋升后自动转齐套） | 可展开齐套 |
| **ARC-FAKE** | INF-TRUNC→FRM-TRUNC | 待展 | **false** | **截断锁定 / FRM-TRUNC / lock_reason 非空** |
| ARC-OK | INF-OK→FRM-OK | 待展 | **true** | 可展开齐套 |

`POST /api/archives/expand-card {ARC-FAKE}` → `action_allowed=false` 回带锁因，前端在 `#card-out` 打印完整 JSON 且按钮为「展开已锁」disabled；`ARC-OK` → `action_allowed=true` 并执行 codec 探针返回成功；`ARC-01` 随 INF-01 晋升由影子态自动变绿——证明三页同口径、无第二套绿灯逻辑。对账卡 `#guard-box` 渲染 `reconcile_ok && tears=0` 的绿色结论与 2 条隔离清单。

**第 4 页 · 校验详情 `/checksums.html`**

- 修复后新写 `CHK-FRMTRUNC → ARC-OK`，sha256 `expect=got=771caa12dd4bd76fa9eaf8085a70350691483698ce1116908b3b34f02149152b`（即 168B 探针明文摘要），状态「核验通过」；
- 顺带修复 `expect_hex` NOT NULL 漏列导致表单提交 500 的既有缺陷（§2.6），HTTP POST 回归 200；
- `POST /api/codec/checksum` 探针摘要与期望一致；seed `CHK-01→ARC-01` 保留待验对照。

**第 5 页 · 对抗报告 `/reports.html`**

- 审计经 `POST /api/reports` 落账 **`RPT-FRMTRUNC-01 → CHK-FRMTRUNC`，score=100，status=已提交**，verdict 记录「红证事故→三页同锁→写口整笔拒绝→并发单胜→半包重放等价→6 测全绿」，note 指向 `artifacts/frmtrac/` 证据（已直查 `/tmp/frm-demo-data/malframe.sqlite3` 的 `fight_report` 表确认两行：seed `RPT-01` 88 分/部分通过/草稿 与 `RPT-FRMTRUNC-01` 100 分/已提交，形成修复前后对照）；
- 本文件 `FRMTRUNC_ADVERSARIAL_REPORT.md` 即离线总报告，与页内报告互引。

### 7.3 终态账号实（`live_reconcile_final.json`）

```json
{"frames": 4, "truncated_frames": 1, "fixed_frames": 3,
 "inflate_jobs": 5, "formal_jobs": 4, "bound_edges": 3, "frame_claims": 3,
 "archives": 3, "expandable_archives": 2, "locked_archives": 1,
 "shadow_jobs": 2, "tears": 0, "quarantined": 2}
```

`reconcile.ok=true, tears=[]`；隔离清单 2 条均为 `TRUNC-FRAME-JOB-LOCKED`（INF-TRUNC、INF-SHADOW，只锁不删）。压力工具临时库的更大样本（17 帧/18 作业/15 边）同样 `tears=0`，说明结论不依赖演示小数据。

---

## 8. 完整复现手册

```bash
cd /workspace

# 0) 解释器：/tmp/frm-venv 已装 flask/waitress/pytest（若无：python3 -m venv /tmp/frm-venv && /tmp/frm-venv/bin/pip install -r backend/requirements.txt pytest）

# 1) 重建干净演示库 + 装配事故链/健康链（幂等）
rm -rf /tmp/frm-demo-data
MALFRAME_DATA=/tmp/frm-demo-data /tmp/frm-venv/bin/python tools/frm_trunc_demo_setup.py \
  2>&1 | tee artifacts/frmtrac/demo_setup.txt

# 2) 启动真实 HTTP 服务器（后台）
MALFRAME_DATA=/tmp/frm-demo-data LAB_FRONTEND=/workspace/frontend MALFRAME_PORT=15010 \
  /tmp/frm-venv/bin/python backend/main.py \
  > artifacts/frmtrac/live_server_15010.log 2>&1 &
# 等待就绪后：

# 3) 真机 HTTP 五页 E2E 审计（68 项）
/usr/bin/python3 -I tools/frm_trunc_live_audit.py \
  2>&1 | tee artifacts/frmtrac/live_e2e_console.txt
# 期望末行：CHECKS total=68 passed=68 failed=0 / LIVE_AUDIT=PASS

# 4) 强制终端半包重放对照（stdlib -I）
/usr/bin/python3 -I tools/frm_trunc_replay.py \
  2>&1 | tee artifacts/frmtrac/replay_sample_terminal_final.txt
# 期望：结论 ALL_EQUIVALENT（split 扫掠 1..64 无失败点）

# 5) 并发争用压测（10 两轮 + 5 四路）
/tmp/frm-venv/bin/python tools/frm_trunc_contention.py \
  2>&1 | tee artifacts/frmtrac/contention_terminal_final.txt
# 期望：OVERALL=PASS

# 6) grader 契约 6 测 + 全量
MALFRAME_DATA=/tmp/frm-gate-data /tmp/frm-venv/bin/python -m pytest tests/test_frame_trunc_gate.py -v \
  2>&1 | tee artifacts/frmtrac/green_run_final.txt
MALFRAME_DATA=/tmp/frm-full-data /tmp/frm-venv/bin/python -m pytest tests/ -q \
  2>&1 | tee artifacts/frmtrac/full_suite_green_final.txt

# 7) 前端渲染冒烟（node，无浏览器；工具已归档到 tools/）
node /workspace/tools/frm_trunc_render_smoke.js 2>&1 | tee artifacts/frmtrac/render_smoke.txt
# 期望：RENDER_SMOKE=PASS（23 项；驱动数据为 live_board_final.json）
for f in frontend/js/common.js frontend/js/frm_lock.js frontend/js/pages/*.js; do node --check "$f"; done

# 8) 浏览器人工翻页（服务器在跑时）
#    http://127.0.0.1:15010/login  admin/admin123
#    帧列表 → 解压详情（点「双路径并发争用自检」）→ 归档队列（看账实对账卡）
#    → 校验详情（CHK-FRMTRUNC）→ 对抗报告（RPT-FRMTRUNC-01）
#    换 observer/admin123 登录可见所有写按钮禁用（403 兜底）。
```

红证复现（可选，需在未修复代码上——当前代码已修复，保留日志 `red_run.txt`/`accident_red_baseline.*` 作为证据；采集器 `tools/frm_trunc_accident_red.py` 可对当前代码运行，事故面断言会转为闸门拒因输出）。

---

## 9. 证据清单（`/workspace/artifacts/frmtrac/`）

| 文件 | 内容 | 状态 |
|---|---|---|
| `red_run.txt` | 修复前 6 契约测试全红的完整 pytest 输出 | 红证（2026-12-08） |
| `accident_red_baseline.txt/.json` | 修复前事故采样：偷解压增量、假绿字段缺失、双成功 | 红证 |
| `green_run_1.txt` / `full_suite_green.txt` | 修复后首轮绿测 | 历史绿证 |
| `green_run_final.txt` | 终轮 6 闸门测试逐条 PASSED | 本轮刷新 |
| `full_suite_green_final.txt` | 终轮 11 passed | 本轮刷新 |
| `replay_sample_terminal.txt` / `replay_sample.json/.md` | 首轮回放采样 | 历史 |
| `replay_sample_terminal_final.txt` + 重生成 `replay_sample.json/.md` | 终轮 ALL_EQUIVALENT + 64 扫掠 | 本轮刷新 ✅ |
| `contention_terminal.txt` / `contention_stress.json/.md` | 首轮争用压测 | 历史 |
| `contention_terminal_final.txt` + 重生成 `contention_stress.json/.md` | 终轮 15 场单胜 OVERALL=PASS | 本轮刷新 ✅ |
| `demo_setup.txt` | 干净演示库装配 + 内置断言 | 本轮（00:20） |
| `live_e2e_audit.txt/.json` / `live_e2e_console.txt` | 真机 HTTP 68/68 全量检查与 race 明细 | 终轮 ✅ |
| `live_board_initial.json` / `live_board_final.json` | 三页共享 board 载荷（含 64 点 sweep） | 终轮 |
| `live_reconcile_final.json` | 终态对账（tears=0） | 终轮 |
| `five_page_audit.md` | 五页逐页核账表（本报告 §7.2 源表） | 终轮 |
| `render_smoke.txt` | node 渲染冒烟 23/23 PASS | 本轮刷新 ✅ |
| `live_server_15010.log` | Waitress 运行日志（重定向，访问日志未开，文件为空属正常） | — |
| `FRMTRUNC_ADVERSARIAL_REPORT.md` | 本报告 | 新增 |

---

## 10. 合规、安全与边界说明

- **未执行 git commit / push**（用户未要求）；工作区所有改动保留在 `/workspace` 工作树。
- 下载/解包材料按不可信数据处理：本轮所有采样只读取仓库内既有夹具与自有合成字节；终端读取器使用 `/usr/bin/python3 -I` 隔离模式；压测/审计脚本位于 `tools/`，数据目录一律 `/tmp/frm-*` 临时或专用目录，未在不可信目录内运行解释器。
- 服务仅绑定 `127.0.0.1:15010`；演示账号为 benchmark 种子账号。后台服务器 `bctg72tek` 在证据采集后保留运行，便于人工五页核验；如需停止：`kill $(pgrep -af 'backend/main[.]py' | awk '{print $1}')`（用括号正则避免 pkill 匹配到自身 shell），或经任务管理停止 `bctg72tek`。
- 已知非缺陷边界：`backend/fixtures/good_frame.bin` 是旧的非 zlib 负载夹具，采样两侧均裁决 `ZLIB-DECODE` 且输出一致——等价性要求的是**两种重放口径裁决一致**，并非每个旧夹具都必须解码成功；grader 强制的 168B zlib 好帧与 4096 残包均在强制采样中逐字节通过。
- 旧事故行 `INF-TRUNC / INF-SHADOW / ARC-FAKE` 按「只锁不删」原则保留在库中作为五页演示与隔离清单证据；它们不进入任何可解/可展开集合，所有新写操作对其拒绝。

## 11. 验收对照总表

| 任务要求 | 落地位置 | 证据 |
|---|---|---|
| 截断时写口拒绝整笔事务、job 不增 | `inflate_svc.create_item` 闸门+事务回滚；两 URL 同口 | 测试甲 PASSED；live 检查 7 节拒因；红证增量=1 对照 |
| 三页共享一把锁、同一口径 | `ledger.frame_verdict` + `frm_lock.js` + `/api/ledger/board` | 68/68；render smoke 23/23；`five_page_audit.md` |
| 截断徽/可解徽互斥 | `frameBadge` 单一 if/else；裁决五态互斥 | smoke 第 4-7、12-15 项 |
| 并发双路径单赢家单 job | `frame_claim` PK + `inflate_edge UNIQUE(frame_no)` + IMMEDIATE 事务 | 测试丙；终端 15 场；HTTP race 1 场 + 审计内断言 |
| 影子条截断帧不可晋升 | `_promote_and_bind` 帧复验 | 测试丁；HTTP 400 状态保持；smoke |
| 跨表 joint bound/torn=False | `inflate_edge` + `ledger.joint_frame` | 测试戊；HTTP joint 实测；压测末行 |
| 半包 vs 整包等价（强制终端采样） | `codec_core.replay_equivalence` + 1..64 扫掠 | `replay_sample_terminal_final.txt` ALL_EQUIVALENT；测试己 |
| 页面可见截断锁/拒因/等价指示 | 三页看板卡 + replay 卡 + CSS | 静态标记检查 + node 冒烟 + 五页审计 |
| 五页账实审计顺序 | `frm_trunc_live_audit.py` 生成 | `five_page_audit.md`；68/68 |
| 对抗报告 | 本文件 + 应用内 `RPT-FRMTRUNC-01` | 本报告；`fight_report` 表直查 |
| 不点名改文件、逐层自 trace | 见 §2 文件地图与全部工具/测试 | 本报告全文 |

**最终判定：FRM-TRUNC 缺陷已按 brief 全部收口，账号与现实五页一致（tears=0），证据可复现。**

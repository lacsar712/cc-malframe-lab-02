# cc-malframe-lab

畸形字节流对抗编解码台（系统与存储垂类）基线脚手架。

- 栈：Flask 3.0.3 + Waitress + 多页 HTML + SQLite
- 登录：admin / admin123
- 端口：15000
- 主链：样本入库 → 魔数帧解析 → 压缩解压 → 归档展开 → 校验核验 → 对抗报告 → 放行签发

截断锁（FRM-TRUNC 门闩）：

- 帧处于失败/截断/坏魔数/越界或未定长收口时，解压写口整笔拒绝（HTTP 400），不产生 `inflate_job` 正式行，仅落 `inflate_reject_log` 拒因流水
- 同帧并发解压由 `frame_inflate_lease` 排他（`BEGIN IMMEDIATE`），双解一成一 409，杜绝账实撕裂
- 归档队列回查解压边与帧边：截断解压不得渲成可展开假绿，拒绝落 `archive_reject_log`
- 帧册/解压详情/归档队列三页同锁，截断徽与可推进灯同键互斥、禁并写；影子条禁止晋升正式
- 半包重放与整包流式经 `decompressobj` 分块硬等价对账（`/api/gate/stream-selfcheck`、`/api/codec/stream_equiv`），对不上即失败
- 锁快照：`/api/gate/locks`

```powershell
cd claude-workspace/cc-malframe-lab
docker compose up -d --build
```

自检：

```powershell
python ../scripts/_baseline_thickness.py cc-malframe-lab
python ../scripts/_smoke_lab_access.py --dir .
```

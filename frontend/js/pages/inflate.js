/* 畸形字节流台 · 压缩层解压 —— FRM-TRUNC 同锁 / 影子晋升闸门 / 双路径并发单胜自检 */
(function () {
  "use strict";
  const api = "/api/inflate";
  const title = "压缩层解压";
  let board = null;

  async function loadBoard() {
    board = await MF.get("/api/ledger/board");
    FrmLock.renderSummary(document.getElementById("lock-summary"), board);
    FrmLock.renderInflateCards(document.getElementById("lock-cards"), board.inflate || []);
    FrmLock.renderInflateTable(document.getElementById("data-table"), (board.inflate || []).slice().reverse());
    return board;
  }

  async function refreshSummary() {
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function refreshAll() {
    await loadBoard();
    await refreshSummary();
  }

  async function postRaw(url, body) {
    const r = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: MF.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {}),
    });
    const data = await r.json().catch(() => ({}));
    return { status: r.status, ok: r.ok, data };
  }

  function bindLockActions() {
    document.addEventListener("click", async (ev) => {
      const btn = ev.target.closest && ev.target.closest("button[data-act]");
      if (!btn || btn.disabled) return;
      const act = btn.dataset.act;
      if (act !== "promote") return;
      const id = btn.dataset.id;
      btn.disabled = true;
      try {
        const res = await MF.post(api + "/" + id + "/status", { status: "正式" });
        MF.flash("✅ 解压条 " + (res.item && res.item.job_no) + " 已晋升正式，事务内补认领 + inflate_edge(bound)", false);
        await refreshAll();
      } catch (ex) {
        MF.flash("⛔ 晋升拒绝：" + (ex.message || String(ex)), true);
        await loadBoard().catch(() => {});
      }
    });
  }

  function bindRace() {
    const makeBtn = document.getElementById("btn-race-make");
    const runBtn = document.getElementById("btn-race-run");
    const out = document.getElementById("race-out");
    const frameInput = document.getElementById("race-frame-no");

    makeBtn.onclick = async () => {
      try {
        const res = await MF.post("/api/ledger/race-frame", {});
        frameInput.value = res.frame_no;
        out.textContent = "已预置定长竞用帧：\n" + JSON.stringify(res, null, 2) +
          "\n\n下一步：点“两路并发解压”。";
        MF.flash("竞用帧已预置：" + res.frame_no, false);
        await refreshAll();
      } catch (ex) { MF.flash(ex, true); }
    };

    runBtn.onclick = async () => {
      const frameNo = (frameInput.value || "").trim();
      if (!frameNo) { MF.flash("请先预置或填写竞用帧号", true); return; }
      runBtn.disabled = true;
      out.textContent = "两路并发请求已发出（Barrier 同刻）…\n";
      const stamp = Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 6);
      const jobA = "INF-WEB-A-" + stamp;
      const jobB = "INF-WEB-B-" + stamp;
      try {
        // 两个路径、两个不同 job_no 同时打同一帧 —— 复现“双路径并发双解”
        const [ra, rb] = await Promise.all([
          postRaw("/api/frames/decompress", { frame_no: frameNo, job_no: jobA }),
          postRaw("/api/inflate/run", { frame_no: frameNo, job_no: jobB }),
        ]);
        const joint = await MF.get("/api/ledger/joint?frame_no=" + encodeURIComponent(frameNo));
        const b = await loadBoard();
        const frameJobs = (b.inflate || []).filter((j) => j.frame_no === frameNo);
        const jrows = joint.joint || [];
        const last = jrows[jrows.length - 1] || {};
        const winners = [ra, rb].filter((r) => r.ok);
        const losers = [ra, rb].filter((r) => !r.ok);
        const singleWinner = winners.length === 1 && frameJobs.length === 1;
        const loserGuarded = losers.length === 1 && losers[0].status === 409 &&
          losers[0].data && losers[0].data.lock_code === "FRAME-CLAIM";
        const edgeOk = last.edge_state === "bound" && last.edge_torn === false &&
          !!last.edge_job_no;
        const pass = singleWinner && loserGuarded && edgeOk;

        const lines = [];
        lines.push("FRM-TRUNC 页面双路径并发争用自检  " + new Date().toISOString());
        lines.push("帧: " + frameNo + "（定长集合）");
        lines.push("");
        lines.push("[路径1 帧册 /api/frames/decompress] job_no=" + jobA);
        lines.push("  -> HTTP " + ra.status + (ra.ok ? " 赢家 item.job_no=" + (ra.data.item && ra.data.item.job_no)
          : " 拒绝 lock_code=" + (ra.data.lock_code || "") + " error=" + (ra.data.error || "")));
        lines.push("");
        lines.push("[路径2 解压详情 /api/inflate/run] job_no=" + jobB);
        lines.push("  -> HTTP " + rb.status + (rb.ok ? " 赢家 item.job_no=" + (rb.data.item && rb.data.item.job_no)
          : " 拒绝 lock_code=" + (rb.data.lock_code || "") + " error=" + (rb.data.error || "")));
        lines.push("");
        lines.push("联查 /api/ledger/joint 末行: edge_job_no=" + last.edge_job_no +
          " edge_state=" + last.edge_state + " edge_torn=" + String(last.edge_torn) +
          " claim_job_no=" + last.claim_job_no);
        lines.push("看板该帧 inflate_job 行数=" + frameJobs.length +
          "（" + frameJobs.map((j) => j.job_no + "/" + j.status).join(", ") + "）");
        lines.push("");
        lines.push("判定: 单胜=" + singleWinner + " 输家409/FRAME-CLAIM=" + loserGuarded +
          " 边bound且未撕裂=" + edgeOk);
        lines.push("结论: " + (pass ? "PASS ✅ 同帧双解只有一个赢家，账实未撕裂"
                                  : "FAIL ❌ 出现双成功/双行/撕裂，请查账"));
        out.textContent = lines.join("\n");
        MF.flash(pass ? "并发自检 PASS：单胜 + 排他拒因 + bound 边" : "并发自检 FAIL，见面板", !pass);
        await refreshSummary();
      } catch (ex) {
        out.textContent += "\n自检异常: " + (ex.message || String(ex));
        MF.flash(ex, true);
      } finally {
        runBtn.disabled = false;
      }
    };
  }

  function bind() {
    MF.wireChrome();
    bindLockActions();
    bindRace();
    document.getElementById("btn-refresh").onclick = () =>
      refreshAll().catch((e) => MF.flash(e, true));
    document.getElementById("btn-board-refresh").onclick = () =>
      loadBoard().then(() => MF.flash("同锁看板已刷新", false))
        .catch((e) => MF.flash(e, true));

    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入（若帧截断将被整笔拒绝）", false);
        e.target.reset();
        await refreshAll();
      } catch (ex) { MF.flash("⛔ 写入拒绝：" + (ex.message || String(ex)), true); await loadBoard().catch(()=>{}); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await MF.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        MF.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { MF.flash(ex, true); }
    };

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const hex = document.getElementById("probe-hex").value.trim();
        const out = await MF.post("/api/codec/inflate", { hex });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { MF.flash(ex, true); }
    };
  }

  function start() {
    bind();
    setTimeout(async () => {
      try { await MF.boot(title); await refreshAll(); }
      catch (e) { MF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

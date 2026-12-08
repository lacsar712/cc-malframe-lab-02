/* 畸形字节流台 · 魔数与帧解析 —— FRM-TRUNC 同锁看板 + 半包重放对照 */
(function () {
  "use strict";
  const api = "/api/frames";
  const title = "魔数与帧解析";
  let board = null;

  async function loadBoard() {
    board = await MF.get("/api/ledger/board");
    FrmLock.renderSummary(document.getElementById("lock-summary"), board);
    FrmLock.renderFrameCards(document.getElementById("lock-cards"), board.frames || []);
    FrmLock.renderFrameTable(document.getElementById("data-table"), (board.frames || []).slice().reverse());
    FrmLock.renderReplay(document.getElementById("replay-box"), board.replay);
    return board;
  }

  async function loadReplayOnly() {
    const data = await MF.get("/api/ledger/replay-samples");
    FrmLock.renderReplay(document.getElementById("replay-box"), data);
  }

  async function refreshSummary() {
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function refreshAll() {
    await loadBoard();
    await refreshSummary();
  }

  function bindLockActions() {
    document.addEventListener("click", async (ev) => {
      const btn = ev.target.closest && ev.target.closest("button[data-act]");
      if (!btn || btn.disabled) return;
      const act = btn.dataset.act;
      if (act !== "decompress") return;
      const frameNo = btn.dataset.frame;
      btn.disabled = true;
      try {
        const res = await MF.post("/api/frames/decompress", { frame_no: frameNo });
        const jobNo = res.item && res.item.job_no;
        MF.flash("✅ 帧册写口受理：" + frameNo + " → " + jobNo +
          "（frame-book 路径；同帧排他单胜，已写 claim + edge bound）", false);
        await refreshAll();
      } catch (ex) {
        MF.flash("⛔ 解压写口拒绝：" + (ex.message || String(ex)), true);
        await loadBoard().catch(() => {});
      }
    });
  }

  function bind() {
    MF.wireChrome();
    bindLockActions();

    document.getElementById("btn-refresh").onclick = () =>
      refreshAll().catch((e) => MF.flash(e, true));
    document.getElementById("btn-board-refresh").onclick = () =>
      loadBoard().then(() => MF.flash("同锁看板已刷新（帧列表/解压详情/归档队列同一口径）", false))
        .catch((e) => MF.flash(e, true));
    const br = document.getElementById("btn-replay-refresh");
    if (br) br.onclick = () =>
      loadReplayOnly().then(() => MF.flash("半包重放对照采样已重新执行", false))
        .catch((e) => MF.flash(e, true));

    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入（裁决口径已重算）", false);
        e.target.reset();
        await refreshAll();
      } catch (ex) { MF.flash(ex, true); }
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
        const out = await MF.post("/api/codec/parse_frame", { hex });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { MF.flash(ex, true); }
    };

    const brp = document.getElementById("btn-probe-replay");
    if (brp) brp.onclick = async () => {
      try {
        const hex = document.getElementById("probe-hex").value.trim();
        if (!hex) { MF.flash("请先粘贴 MF01 帧 hex", true); return; }
        const split = parseInt(document.getElementById("probe-split").value || "5", 10) || 5;
        const out = await MF.post("/api/codec/replay_equivalence", { hex, split });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
        MF.flash(out.equivalent ? "半包重放等价 ✓（status/code/out_hex 全一致）"
                                : "半包重放不等价 ✗", !out.equivalent);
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

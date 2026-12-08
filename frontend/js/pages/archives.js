/* 畸形字节流台 · 归档展开 —— FRM-TRUNC 队列同锁 / 假绿收口 / 账实对账面板 */
(function () {
  "use strict";
  const api = "/api/archives";
  const title = "归档展开";
  let board = null;

  async function loadBoard() {
    board = await MF.get("/api/ledger/board");
    FrmLock.renderSummary(document.getElementById("lock-summary"), board);
    FrmLock.renderArchiveCards(document.getElementById("lock-cards"), board.archives || []);
    FrmLock.renderArchiveTable(document.getElementById("data-table"), (board.archives || []).slice().reverse());
    renderGuard(board);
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

  function renderGuard(b) {
    const box = document.getElementById("guard-box");
    if (!box || !b) return;
    const tears = b.tears || [];
    const quar = b.quarantined || [];
    const c = b.counts || {};
    if (b.reconcile_ok !== false && tears.length === 0) {
      box.innerHTML =
        '<div class="guard-ok">✅ 账实一致：tears=0 · 帧 ' + (c.frames ?? 0) +
        "（截断 " + (c.truncated_frames ?? 0) + " / 定长 " + (c.fixed_frames ?? 0) + "）· 作业 " +
        (c.inflate_jobs ?? 0) + " · bound 边 " + (c.bound_edges ?? 0) + " · 认领 " +
        (c.frame_claims ?? 0) + " · 归档 " + (c.archives ?? 0) + "（可展 " +
        (c.expandable_archives ?? 0) + " / 锁定 " + (c.locked_archives ?? 0) +
        "）· 影子隔离 " + (c.quarantined ?? quar.length) + " 条。</div>" +
        (quar.length ? '<ul class="guard-list">' + quar.map((q) =>
          '<li class="quar">🟡 [' + FrmLock.esc(q.kind) + "] " + FrmLock.esc(q.ref) +
          "（帧 " + FrmLock.esc(q.frame_no) + "，状态 " + FrmLock.esc(q.status) + "）：" +
          FrmLock.esc(q.detail) + "</li>").join("") + "</ul>" : "");
      return;
    }
    box.innerHTML = '<ul class="guard-list">' +
      tears.map((t) => '<li class="tear">🔴 [' + FrmLock.esc(t.kind) + "] " + FrmLock.esc(t.ref) +
        "：" + FrmLock.esc(t.detail) + "</li>").join("") +
      quar.map((q) => '<li class="quar">🟡 [' + FrmLock.esc(q.kind) + "] " + FrmLock.esc(q.ref) +
        "：" + FrmLock.esc(q.detail) + "</li>").join("") + "</ul>";
  }

  function bindLockActions() {
    document.addEventListener("click", async (ev) => {
      const btn = ev.target.closest && ev.target.closest("button[data-act]");
      if (!btn || btn.disabled) return;
      const act = btn.dataset.act;
      if (act !== "expand-card") return;
      const arcNo = btn.dataset.arc;
      const out = document.getElementById("card-out");
      btn.disabled = true;
      try {
        const res = await MF.post("/api/archives/expand-card", { arc_no: arcNo });
        if (out) out.textContent = JSON.stringify(res, null, 2);
        if (res.action_allowed) {
          MF.flash("✅ 归档卡 " + arcNo + " 齐套可展，codec 展开探针已执行（见下方 JSON）", false);
        } else {
          MF.flash("⛔ 归档卡 " + arcNo + " 展开被同锁口径阻止：" +
            (res.action_block_reason || "不可展开"), true);
        }
      } catch (ex) {
        MF.flash("展开核对失败：" + (ex.message || String(ex)), true);
      } finally {
        btn.disabled = false;
      }
    });
  }

  function bind() {
    MF.wireChrome();
    bindLockActions();
    document.getElementById("btn-refresh").onclick = () =>
      refreshAll().catch((e) => MF.flash(e, true));
    document.getElementById("btn-board-refresh").onclick = () =>
      loadBoard().then(() => MF.flash("同锁看板已刷新", false))
        .catch((e) => MF.flash(e, true));
    const br = document.getElementById("btn-recon-refresh");
    if (br) br.onclick = async () => {
      try {
        const rec = await MF.get("/api/ledger/reconcile");
        renderGuard(rec);
        MF.flash(rec.ok ? "对账完成：tears=0" : "对账发现撕裂 " + rec.tears.length + " 条", !rec.ok);
        await loadBoard();
      } catch (e) { MF.flash(e, true); }
    };

    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入（卡片 expandable 由同锁裁决重算）", false);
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
        const out = await MF.post("/api/codec/expand_archive", { hex });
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

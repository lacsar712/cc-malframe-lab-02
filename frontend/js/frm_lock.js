/* FRM-TRUNC 三页同锁看板 · 共享渲染器（帧列表 / 解压详情 / 归档队列同一裁决口径） */
(function () {
  "use strict";

  const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ESC_MAP[c]);
  }
  function writable() {
    return !window.MF || typeof MF.canWrite !== "function" || MF.canWrite();
  }
  function shortHex(h, n) {
    const s = String(h || "");
    if (!s) return '<span class="muted">∅（空）</span>';
    const cut = n || 28;
    return '<code title="' + esc(s) + '">' + esc(s.length > cut ? s.slice(0, cut) + "…" : s) + "</code>";
  }
  function boolChip(ok, okText, badText) {
    return ok ? '<span class="chip ok">' + esc(okText) + "</span>"
              : '<span class="chip warn">' + esc(badText) + "</span>";
  }

  // 截断徽与可解徽禁并写：每行只输出裁决给出的唯一徽
  function frameBadge(r) {
    if (r.truncated === true || r.lock_code === "FRM-TRUNC" || r.locked === true && r.lock_code) {
      return '<span class="chip warn" title="' + esc(r.lock_reason || "") + '">⛔ ' +
             esc(r.lock_code || "FRM-TRUNC") + " 截断锁</span>";
    }
    return '<span class="chip ok">✓ 定长可解</span>';
  }

  function queuePill(a) {
    if (a.queue_state === "截断锁定") return '<span class="chip warn">⛔ 截断锁定</span>';
    if (a.queue_state === "可展开齐套") return '<span class="chip ok">✓ 可展开齐套</span>';
    return '<span class="chip" style="background:#92400e;color:#fde68a">◌ 影子待正式</span>';
  }

  function renderSummary(el, b) {
    if (!el || !b) return;
    const c = b.counts || {};
    const replay = b.replay || {};
    const tearOk = b.reconcile_ok !== false && !(b.tears && b.tears.length);
    el.innerHTML =
      '<div class="lock-summary-row">' +
        '<span class="chip">帧主行 ' + (c.frames ?? 0) + "</span>" +
        boolChip((c.truncated_frames ?? 0) === 0, "截断锁 0", "⛔ 截断帧 " + (c.truncated_frames ?? 0)) +
        '<span class="chip ok">定长集合 ' + (c.fixed_frames ?? 0) + "</span>" +
        '<span class="chip">解压作业 ' + (c.inflate_jobs ?? 0) + "</span>" +
        '<span class="chip ok">正式挂靠边 ' + (c.bound_edges ?? 0) + "</span>" +
        '<span class="chip" style="background:#92400e;color:#fde68a">影子条 ' + (c.shadow_jobs ?? 0) + "</span>" +
        '<span class="chip ok">归档可展 ' + (c.expandable_archives ?? 0) + "</span>" +
        boolChip(tearOk, "账实一致 tears=0", "账实撕裂 tears=" + ((b.tears || []).length)) +
        boolChip(replay.all_equivalent === true, "流式等价 ✓", "流式等价 ✗") +
      "</div>" +
      '<p class="muted lock-caliber">唯一口径：' + esc(b.caliber || "") +
        " · 生成 " + esc(b.generated_at || "") +
        (replay.all_equivalent === true ? " · 半包重放 " + (replay.case_count || 0) + " 组 + split 扫掠全部等价" : "") +
      "</p>";
  }

  function actionButton(act, attrs, label, disabled, title) {
    const dis = disabled || !writable();
    return '<button type="button" class="mini ' + (dis ? "is-disabled" : "") +
      '" data-act="' + act + '" ' + attrs + (dis ? " disabled" : "") +
      (title ? ' title="' + esc(title) + '"' : "") + ">" + esc(label) + "</button>";
  }

  function renderFrameCards(el, frames) {
    if (!el) return;
    const list = (frames || []).slice().reverse();
    if (!list.length) { el.innerHTML = '<p class="muted">暂无帧主行</p>'; return; }
    el.innerHTML = '<div class="lock-cards">' + list.map((r) => {
      const locked = r.truncated === true || !!r.lock_code;
      const bound = r.formal_bound === true || !!r.edge_job_no;
      let btn;
      if (locked) {
        btn = actionButton("decompress", 'data-frame="' + esc(r.frame_no) + '"',
          "解压写口已锁", true, r.lock_reason);
      } else if (bound) {
        btn = actionButton("decompress", 'data-frame="' + esc(r.frame_no) + '"',
          "已正式解压：" + (r.edge_job_no || ""), true, "同帧排他：已有正式挂靠边 " + (r.edge_job_no || ""));
      } else {
        btn = actionButton("decompress", 'data-frame="' + esc(r.frame_no) + '"',
          "点开解压写口", false, "帧已定长，经 /api/frames/decompress 整笔写入（同帧排他）");
      }
      return '<div class="lock-card ' + (locked ? "is-locked" : "is-ready") + '">' +
        '<div class="lc-head"><span class="lc-title">' + esc(r.frame_no) + "</span>" + frameBadge(r) + "</div>" +
        '<div class="lc-kv">长度域声明 <b>' + esc(r.declared_len ?? r.payload_len) + "</b> 字节 · 实测收到 <b>" +
          esc(r.observed_len_verdict ?? r.observed_len ?? "?") + "</b> 字节" +
          (r.missing_len ? ' · <span class="lc-missing">缺 ' + esc(r.missing_len) + " 字节半包</span>" : "") + "</div>" +
        '<div class="lc-kv">帧册状态 ' + MF.chipForStatus(r.status) + " · 样本 " + esc(r.sample_tag || "") + "</div>" +
        '<div class="lc-kv">正式挂靠：' + (r.edge_job_no ? '<code>' + esc(r.edge_job_no) + "</code>（" + esc(r.edge_state || "bound") + "）"
          : '<span class="muted">无挂靠边（不得有正式解压行绑残包）</span>') + "</div>" +
        '<div class="lc-reason ' + (locked ? "is-lock" : "is-ok") + '">' +
          esc(locked ? r.lock_reason : "定长集合内：帧列表/解压详情/归档队列同读此口径，解压写口开放且同帧单胜。") + "</div>" +
        '<div class="lc-actions">' + btn + "</div>" +
      "</div>";
    }).join("") + "</div>";
  }

  function renderInflateCards(el, inflate) {
    if (!el) return;
    const list = (inflate || []).slice().reverse();
    if (!list.length) { el.innerHTML = '<p class="muted">暂无解压作业</p>'; return; }
    el.innerHTML = '<div class="lock-cards">' + list.map((r) => {
      const locked = r.frame_truncated === true || !!r.lock_code;
      const shadow = r.is_shadow === true;
      let btn;
      if (locked) {
        btn = actionButton("promote", 'data-id="' + esc(r.id) + '"', "晋升正式已拒", true, r.lock_reason);
      } else if (r.formal === true && r.bound === true) {
        btn = actionButton("promote", 'data-id="' + esc(r.id) + '"', "已正式挂靠", true, "正式作业且 edge=bound");
      } else if (r.can_promote === true) {
        btn = actionButton("promote", 'data-id="' + esc(r.id) + '"', "晋升正式并绑定", false,
          "定长帧上的影子条晋升：原子认领 + 写 inflate_edge(bound)");
      } else {
        btn = actionButton("promote", 'data-id="' + esc(r.id) + '"', "晋升正式", false, "");
      }
      return '<div class="lock-card ' + (locked ? "is-locked" : shadow ? "is-shadow" : "is-ready") + '">' +
        '<div class="lc-head"><span class="lc-title"><code>' + esc(r.job_no) + "</code></span>" +
          MF.chipForStatus(r.status) + "</div>" +
        '<div class="lc-kv">帧 <code>' + esc(r.frame_no) + "</code> · 帧裁决：" + esc(r.frame_verdict_state || "?") +
          "（声明 " + esc(r.declared_len ?? "?") + " / 实测 " + esc(r.observed_len_verdict ?? "?") + "）</div>" +
        '<div class="lc-kv">挂靠边：' + (r.edge_state ? '<span class="chip ok">' + esc(r.edge_state) + "</span>"
          : '<span class="muted">无边</span>') + " · edge_torn=" + (r.edge_torn ? '<span class="lc-missing">true</span>' : "false") +
          " · " + (shadow ? '<span class="chip" style="background:#92400e;color:#fde68a">影子条·不得晋升正式</span>'
                          : '<span class="chip ok">正式账</span>') + "</div>" +
        (locked ? '<div class="lc-reason is-lock">' + esc(r.lock_reason) + "</div>"
                : '<div class="lc-reason is-ok">解压详情与帧列表、归档队列共用同一帧定长裁决。</div>') +
        '<div class="lc-actions">' + btn + "</div>" +
      "</div>";
    }).join("") + "</div>";
  }

  function renderArchiveCards(el, archives) {
    if (!el) return;
    const list = (archives || []).slice().reverse();
    if (!list.length) { el.innerHTML = '<p class="muted">暂无归档卡</p>'; return; }
    el.innerHTML = '<div class="lock-cards queue-cards">' + list.map((a) => {
      const cls = a.expandable ? "is-ready" : (a.locked ? "is-locked" : "is-shadow");
      let btn;
      if (a.expandable) {
        btn = actionButton("expand-card", 'data-arc="' + esc(a.arc_no) + '"', "展开核对（codec 探针）", false,
          "定长帧 + 正式 bound 解压键齐备");
      } else if (a.locked) {
        btn = actionButton("expand-card", 'data-arc="' + esc(a.arc_no) + '"', "展开已锁", true, a.lock_reason);
      } else {
        btn = actionButton("expand-card", 'data-arc="' + esc(a.arc_no) + '"', "影子未正式·不可展", true, a.block_reason);
      }
      return '<div class="lock-card ' + cls + '">' +
        '<div class="lc-head"><span class="lc-title"><code>' + esc(a.arc_no) + "</code></span>" + queuePill(a) + "</div>" +
        '<div class="lc-kv">解压键 <code>' + esc(a.job_no) + "</code>（作业状态 " + esc(a.job_status || "?") +
          "）→ 帧 <code>" + esc(a.frame_no || "?") + "</code>（" + esc(a.frame_state || "?") + "）</div>" +
        '<div class="lc-kv">内层条目 ' + esc(a.inner_count) + " · 深度 " + esc(a.depth) + " · 队列状态 " +
          MF.chipForStatus(a.status) + "</div>" +
        '<div class="lc-kv">对账字段：expandable=<b>' + String(a.expandable) + "</b> · lock_code=" +
          (a.lock_code ? '<b class="lc-code">' + esc(a.lock_code) + "</b>" : '<span class="muted">空</span>') +
          (a.block_code ? " · block_code=" + esc(a.block_code) : "") + "</div>" +
        '<div class="lc-reason ' + (a.locked ? "is-lock" : a.expandable ? "is-ok" : "is-shadow-reason") + '">' +
          esc(a.lock_reason || a.block_reason || "齐套，可展开。") + "</div>" +
        '<div class="lc-actions">' + btn + "</div>" +
      "</div>";
    }).join("") + "</div>";
  }

  function renderFrameTable(el, rows) {
    if (!el) return;
    const list = rows || [];
    if (!list.length) { el.innerHTML = '<p class="muted">暂无数据</p>'; return; }
    el.innerHTML = "<table class='lock-table'><thead><tr>" +
      "<th>ID</th><th>帧单号</th><th>样本</th><th>声明/实测</th><th>帧册状态</th><th>定长裁决</th><th>挂靠边</th><th>写口操作</th>" +
      "</tr></thead><tbody>" + list.map((r) => {
        const locked = r.truncated === true || !!r.lock_code;
        const bound = r.formal_bound === true || !!r.edge_job_no;
        const btn = locked
          ? actionButton("decompress", 'data-frame="' + esc(r.frame_no) + '"', "拒绝解压", true, r.lock_reason)
          : bound
            ? actionButton("decompress", 'data-frame="' + esc(r.frame_no) + '"', "已解压", true, r.edge_job_no)
            : actionButton("decompress", 'data-frame="' + esc(r.frame_no) + '"', "解压", false, "");
        return "<tr" + (locked ? ' class="row-locked"' : "") + ">" +
          "<td>" + esc(r.id) + "</td>" +
          "<td><code>" + esc(r.frame_no) + "</code></td>" +
          "<td>" + esc(r.sample_tag || "") + "</td>" +
          "<td>" + esc(r.declared_len ?? r.payload_len) + " / " + esc(r.observed_len_verdict ?? r.observed_len ?? "—") + "</td>" +
          "<td>" + MF.chipForStatus(r.status) + "</td>" +
          "<td>" + frameBadge(r) + (r.lock_reason ? '<div class="cell-reason" title="' + esc(r.lock_reason) + '">' + esc(r.lock_reason.slice(0, 46)) + "…</div>" : "") + "</td>" +
          "<td>" + (r.edge_job_no ? "<code>" + esc(r.edge_job_no) + "</code> " + esc(r.edge_state || "") : '<span class="muted">—</span>') + "</td>" +
          "<td>" + btn + "</td></tr>";
      }).join("") + "</tbody></table>";
  }

  function renderInflateTable(el, rows) {
    if (!el) return;
    const list = rows || [];
    if (!list.length) { el.innerHTML = '<p class="muted">暂无数据</p>'; return; }
    el.innerHTML = "<table class='lock-table'><thead><tr>" +
      "<th>ID</th><th>解压单号</th><th>帧单号</th><th>状态</th><th>帧定长裁决</th><th>挂靠边</th><th>账性</th><th>操作</th>" +
      "</tr></thead><tbody>" + list.map((r) => {
        const locked = r.frame_truncated === true || !!r.lock_code;
        let btn;
        if (locked) btn = actionButton("promote", 'data-id="' + esc(r.id) + '"', "晋升被拒", true, r.lock_reason);
        else if (r.formal === true && r.bound === true) btn = actionButton("promote", 'data-id="' + esc(r.id) + '"', "已正式", true, "");
        else btn = actionButton("promote", 'data-id="' + esc(r.id) + '"', "晋升正式", false, "");
        return "<tr" + (locked ? ' class="row-locked"' : "") + ">" +
          "<td>" + esc(r.id) + "</td>" +
          "<td><code>" + esc(r.job_no) + "</code></td>" +
          "<td><code>" + esc(r.frame_no) + "</code></td>" +
          "<td>" + MF.chipForStatus(r.status) + "</td>" +
          "<td>" + frameBadge(r) + (r.lock_reason ? '<div class="cell-reason" title="' + esc(r.lock_reason) + '">' + esc(r.lock_reason.slice(0, 40)) + "…</div>" : "") + "</td>" +
          "<td>" + (r.edge_state ? '<span class="chip ok">' + esc(r.edge_state) + "</span> edge_torn=" + String(r.edge_torn) : '<span class="muted">无边</span>') + "</td>" +
          "<td>" + (r.is_shadow ? '<span class="chip" style="background:#92400e;color:#fde68a">影子</span>' : '<span class="chip ok">正式</span>') + "</td>" +
          "<td>" + btn + "</td></tr>";
      }).join("") + "</tbody></table>";
  }

  function renderArchiveTable(el, rows) {
    if (!el) return;
    const list = rows || [];
    if (!list.length) { el.innerHTML = '<p class="muted">暂无数据</p>'; return; }
    el.innerHTML = "<table class='lock-table'><thead><tr>" +
      "<th>ID</th><th>归档单号</th><th>解压键</th><th>内层/深度</th><th>状态</th><th>队列裁决</th><th>锁码/拒因</th><th>操作</th>" +
      "</tr></thead><tbody>" + list.map((a) => {
        const btn = a.expandable
          ? actionButton("expand-card", 'data-arc="' + esc(a.arc_no) + '"', "展开核对", false, "")
          : actionButton("expand-card", 'data-arc="' + esc(a.arc_no) + '"', a.locked ? "已锁" : "不可展", true,
            a.lock_reason || a.block_reason);
        return "<tr" + (a.locked ? ' class="row-locked"' : a.expandable ? ' class="row-ready"' : "") + ">" +
          "<td>" + esc(a.id) + "</td>" +
          "<td><code>" + esc(a.arc_no) + "</code></td>" +
          "<td><code>" + esc(a.job_no) + "</code><br><span class='muted'>→ " + esc(a.frame_no || "?") + "</span></td>" +
          "<td>" + esc(a.inner_count) + " / " + esc(a.depth) + "</td>" +
          "<td>" + MF.chipForStatus(a.status) + "</td>" +
          "<td>" + queuePill(a) + ' <b>expandable=' + String(a.expandable) + "</b></td>" +
          "<td>" + (a.lock_code ? '<b class="lc-code">' + esc(a.lock_code) + "</b>" : (a.block_code ? esc(a.block_code) : '<span class="muted">—</span>')) +
            '<div class="cell-reason" title="' + esc(a.lock_reason || a.block_reason || "") + '">' +
            esc((a.lock_reason || a.block_reason || "").slice(0, 42)) + (a.lock_reason || a.block_reason ? "…" : "") + "</div></td>" +
          "<td>" + btn + "</td></tr>";
      }).join("") + "</tbody></table>";
  }

  function renderReplay(el, data) {
    if (!el) return;
    if (!data) { el.innerHTML = '<p class="muted">暂无采样数据</p>'; return; }
    const sweepN = (data.split_sweep || []).length;
    const head = '<div class="replay-head">' +
      boolChip(data.all_equivalent === true, "半包重放与整包流式全部等价 ✓", "存在不等价 ✗") +
      '<span class="muted">定点样本 ' + (data.case_count || (data.cases || []).length) +
        " 组；split 扫掠 1.." + sweepN + "：" +
        (data.sweep_all_match ? sweepN + "/" + sweepN + " 等价且输出一致 ✅" : "存在失败 ❌") + "</span></div>";
    const rows = (data.cases || []).map((c) => {
      const w = c.whole || {}, h = c.half || {};
      return "<tr" + (c.equivalent ? "" : ' class="row-locked"') + ">" +
        "<td><code>" + esc(c.name) + "</code><div class='cell-reason'>" + esc(c.desc) + "</div></td>" +
        "<td>" + esc(c.split) + "</td>" +
        "<td>" + MF.chipForStatus(w.status || "") + "<br><code>" + esc(w.code) + "</code></td>" +
        "<td>" + MF.chipForStatus(h.status || "") + "<br><code>" + esc(h.code) + "</code></td>" +
        "<td>" + shortHex(w.out_hex, 20) + "</td>" +
        "<td>" + shortHex(h.out_hex, 20) + "</td>" +
        "<td>" + (c.equivalent ? '<span class="chip ok">等价</span>' : '<span class="chip warn">不等价</span>') + "</td>" +
      "</tr>";
    }).join("");
    el.innerHTML = head +
      '<table class="lock-table replay-table"><thead><tr><th>采样</th><th>split</th><th>整包</th><th>半包流式</th><th>整包 out_hex</th><th>半包 out_hex</th><th>对照</th></tr></thead>' +
      "<tbody>" + rows + "</tbody></table>" +
      '<p class="muted">判据：成功样本两侧 out_hex 逐字符相同；FRM-TRUNC 样本两侧 code 均为 FRM-TRUNC 且 out_hex 为空（残包不吐内层膨胀）。终端同口径采样见 tools/frm_trunc_replay.py 与 artifacts/frmtrac/replay_sample.md。</p>';
  }

  window.FrmLock = {
    esc, writable, frameBadge, queuePill, renderSummary,
    renderFrameCards, renderInflateCards, renderArchiveCards,
    renderFrameTable, renderInflateTable, renderArchiveTable, renderReplay,
  };
})();

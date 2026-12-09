window.MF = {
  tokenKey: "malframe_token",
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (_) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (_) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Malframe-Token"] = token;
    return h;
  },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (_) {}
        this.setToken("");
        location.href = "/login";
      };
    }
    document.querySelectorAll("nav.mf-bottom a").forEach((a) => {
      if (location.pathname.endsWith(a.getAttribute("href"))) a.classList.add("active");
    });
  },
  chipForStatus(st) {
    const s = String(st || "");
    if (["失败", "截断", "坏魔数", "越界"].some((x) => s.includes(x))) return '<span class="chip warn">' + s + "</span>";
    if (["正式", "已签发", "已完成"].some((x) => s.includes(x))) return '<span class="chip ok">' + s + "</span>";
    return '<span class="chip">' + s + "</span>";
  },
  // 截断锁灯与可推进灯互斥：同键只择一边，绝不并写
  lockChips(row) {
    if (!row) return "";
    if (row.trunc_lock) {
      return '<span class="chip lock-bad" title="' + this.esc(row.lock_reason || "截断锁") + '">截断锁</span>';
    }
    if (row.inflatable) return '<span class="chip lock-ok" title="' + this.esc(row.lock_reason || "帧已定长") + '">可解压</span>';
    if (row.expandable) return '<span class="chip lock-ok" title="' + this.esc(row.lock_reason || "正式解压齐套") + '">可展开</span>';
    return '<span class="chip lock-bad">截断锁</span>';
  },
  esc(s) {
    return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  },
  renderLockTable(el, rows, keyName) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = '<p class="muted">暂无记录</p>'; return; }
    el.innerHTML = "<table><thead><tr><th>键</th><th>状态</th><th>锁灯（互斥择边）</th><th>拒因/说明</th></tr></thead><tbody>" +
      rows.map((r) => {
        const key = r[keyName] ?? r.frame_no ?? r.job_no ?? r.arc_no ?? "";
        return "<tr><td>" + this.esc(key) + "</td><td>" + this.chipForStatus(r.status) +
          "</td><td>" + this.lockChips(r) + "</td><td class=\"muted\">" + this.esc(r.lock_reason || "") + "</td></tr>";
      }).join("") + "</tbody></table>";
  },
  renderRejectTable(el, rows, keyName) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = '<p class="muted">无拒因流水（无整笔拒绝）</p>'; return; }
    el.innerHTML = "<table><thead><tr><th>键</th><th>拒因意图</th><th>时间</th></tr></thead><tbody>" +
      rows.map((r) => "<tr><td>" + this.esc(r[keyName] ?? "") + "</td><td><span class=\"chip warn\">拒</span> " +
        this.esc(r.reason || "") + "</td><td class=\"muted\">" + this.esc(r.created_at || "") + "</td></tr>").join("") +
      "</tbody></table>";
  },
  renderStreamBadge(el, data) {
    if (!el) return;
    if (!data) { el.innerHTML = '<span class="chip">流式等价：未检</span>'; return; }
    if (data.hard_pass) {
      el.innerHTML = '<span class="chip lock-ok">流式等价硬标：通过</span>' +
        (data.checks || []).map((c) => '<div class="stream-line ' + (c.pass ? "pass" : "fail") + '">' +
          '<span class="dot"></span>' + this.esc(c.vector) + " · " +
          (c.pass ? "符合" : "不符合") + " · " + this.esc(c.expected || "") + "</div>").join("");
    } else {
      el.innerHTML = '<span class="chip lock-bad">流式等价硬标：未过</span>' +
        (data.checks || []).map((c) => '<div class="stream-line ' + (c.pass ? "pass" : "fail") + '">' +
          '<span class="dot"></span>' + this.esc(c.vector) + " · " + (c.pass ? "符合" : "不符合") + "</div>").join("");
    }
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (_) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "dispatcher") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = .5;
        el.querySelectorAll("input,button,select,textarea").forEach(i => i.disabled = true);
      });
    }
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = '<span class="chip ok">当前无阻断提示</span>';
        return;
      }
      box.innerHTML = "<p class=\"muted\">共 " + data.count + " 条</p><ul>" +
        data.items.slice(0, 12).map(i => "<li>" + this.chipForStatus(i.kind) + " " + i.ref + " · " + i.text + "</li>").join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    el.innerHTML = "<p>" + (readiness.summary_zh || "") + "</p>" + (readiness.checks || []).map(c =>
      '<div class="chip ' + (c.ok ? "ok" : "warn") + '">' + c.title + ": " + (c.ok ? "可继续" : "阻断") + '</div> <span class="muted">' + c.detail + "</span><br/>"
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.reason || ("HTTP " + r.status));
    return data;
  },
  async api(method, url, body) {
    if (method === "GET") return this.get(url);
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class=\"muted\">暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? [...new Set([...prefer, ...Object.keys(rows[0])])] : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map(k => "<th>" + k + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map(r => "<tr>" + keys.map(k => {
        if (k === "status") return "<td>" + MF.chipForStatus(r[k]) + "</td>";
        return "<td>" + (r[k] ?? "") + "</td>";
      }).join("") + "</tr>").join("") + "</tbody></table>";
  },
  flash(msg, err) {
    const bar = document.getElementById("flash-bar");
    if (!bar) { alert(msg); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!err);
    bar.textContent = String(msg && msg.message ? msg.message : msg);
  }
};
MF.wireChrome();

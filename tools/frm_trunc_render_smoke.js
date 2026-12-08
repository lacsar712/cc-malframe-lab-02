/* 一次性 node 渲染冒烟：用真机审计落盘的 board_final 驱动 frm_lock.js 全部渲染器。 */
const fs = require("fs");
global.window = global;
global.MF = {
  canWrite: () => true,
  chipForStatus(st) {
    const s = String(st || "");
    if (["失败", "截断", "坏魔数", "越界"].some((x) => s.includes(x)))
      return '<span class="chip warn">' + s + "</span>";
    if (["正式", "已签发", "已完成"].some((x) => s.includes(x)))
      return '<span class="chip ok">' + s + "</span>";
    return '<span class="chip">' + s + "</span>";
  },
};
require("/workspace/frontend/js/frm_lock.js");
const board = JSON.parse(fs.readFileSync(
  "/workspace/artifacts/frmtrac/live_board_final.json", "utf8"));

let failures = 0;
function check(name, cond, extra) {
  console.log((cond ? "  [RENDER-PASS] " : "  [RENDER-FAIL] ") + name + (extra ? " — " + extra : ""));
  if (!cond) failures++;
}
function el() { return { _h: "", set innerHTML(v) { this._h = v; }, get innerHTML() { return this._h; } }; }
function cardOf(html, key) {
  // 按卡片边界切分，返回包含 key 的那张完整 lock-card 片段
  const segs = html.split(/<div class="lock-card /).slice(1).map((s) => "<div class=\"lock-card " + s);
  return segs.find((s) => s.includes(key)) || "";
}
function btnOf(card, act, keyAttr, keyVal) {
  const m = card.match(new RegExp("<button[^>]*data-act=\"" + act + "\"[^>]*" + keyAttr + "=\"" + keyVal + "\"[^>]*>"));
  return m ? m[0] : "";
}

let e = el();
FrmLock.renderSummary(e, board);
check("summary 含账实一致 tears=0", e._h.includes("账实一致 tears=0"));
check("summary 含流式等价 ✓", e._h.includes("流式等价 ✓"));
check("summary 含唯一口径说明", e._h.includes("唯一口径"));

e = el();
FrmLock.renderFrameCards(e, board.frames);
check("frame cards 含 FRM-TRUNC 截断锁文案", e._h.includes("FRM-TRUNC") && e._h.includes("截断锁"));
const truncCard = cardOf(e._h, 'data-frame="FRM-TRUNC"');
check("frame 截断卡含 声明999/实测0/缺999 拒因全文",
  truncCard.includes("长度域声明 <b>999</b>") && truncCard.includes("实测收到 <b>0</b>") &&
  truncCard.includes('<span class="lc-missing">缺 999 字节半包</span>'));
check("截断帧卡片写口按钮禁用且文案为解压写口已锁",
  truncCard.includes('data-act="decompress"') && btnOf(truncCard, "decompress", "data-frame", "FRM-TRUNC").includes("disabled") &&
  truncCard.includes("解压写口已锁"));
const okCard = cardOf(e._h, 'data-frame="FRM-OK"');
check("FRM-OK 卡片显示定长可解与已正式解压 INF-OK",
  okCard.includes("定长可解") && okCard.includes("INF-OK") &&
  okCard.includes("已正式解压：INF-OK") && btnOf(okCard, "decompress", "data-frame", "FRM-OK").includes("disabled"));

e = el();
FrmLock.renderInflateCards(e, board.inflate);
check("inflate cards 含 INF-SHADOW 且晋升按钮禁用", e._h.includes("INF-SHADOW") && e._h.includes("晋升正式已拒"));
check("inflate cards 含 FRM-TRUNC 拒因全文", e._h.includes("压缩解压写口整笔拒绝"));
check("INF-01 晋升后显示已正式挂靠", e._h.includes("已正式挂靠"));
check("INF-OK 显示 edge bound / edge_torn=false", e._h.includes(">bound</span>") && e._h.includes("edge_torn=false"));

e = el();
FrmLock.renderArchiveCards(e, board.archives);
check("archive cards ARC-FAKE 截断锁定 + expandable=false + lock_code",
  e._h.includes("ARC-FAKE") && e._h.includes("截断锁定") &&
  e._h.includes("expandable=<b>false</b>") && e._h.includes("FRM-TRUNC"));
const fakeArc = cardOf(e._h, 'data-arc="ARC-FAKE"');
check("ARC-FAKE 展开按钮禁用（展开已锁）",
  fakeArc.includes('data-arc="ARC-FAKE"') && btnOf(fakeArc, "expand-card", "data-arc", "ARC-FAKE").includes("disabled") &&
  fakeArc.includes("展开已锁"));
const okArc = cardOf(e._h, 'data-arc="ARC-OK"');
check("ARC-OK 可展开齐套且按钮可点（本卡按钮无 disabled）",
  okArc.includes("可展开齐套") && okArc.includes('data-arc="ARC-OK"') &&
  okArc.includes(">展开核对（codec 探针）</button>") &&
  !btnOf(okArc, "expand-card", "data-arc", "ARC-OK").includes("disabled"));
const arc01 = cardOf(e._h, 'data-arc="ARC-01"');
check("ARC-01 晋升后为可展开齐套", arc01.includes("可展开齐套") && arc01.includes("expandable=<b>true</b>"));

e = el();
FrmLock.renderFrameTable(e, board.frames.slice().reverse());
check("frame table 含 row-locked 与拒绝解压", e._h.includes("row-locked") && e._h.includes("拒绝解压"));
e = el();
FrmLock.renderInflateTable(e, board.inflate.slice().reverse());
check("inflate table 含 row-locked 与晋升被拒", e._h.includes("row-locked") && e._h.includes("晋升被拒"));
e = el();
FrmLock.renderArchiveTable(e, board.archives.slice().reverse());
check("archive table 含 expandable 列与锁码", e._h.includes("expandable=") && e._h.includes("FRM-TRUNC"));

e = el();
FrmLock.renderReplay(e, board.replay);
check("replay 面板含全部等价头", e._h.includes("半包重放与整包流式全部等价 ✓"));
check("replay 面板含 5 用例与 FRM-TRUNC 对照行", e._h.includes("trunc-4096-sliver") &&
  (e._h.match(/FRM-TRUNC/g) || []).length >= 4 && e._h.includes(">等价</span>"));
check("replay 面板含 split 扫掠动态计数 64/64", e._h.includes("split 扫掠 1..64") && e._h.includes("64/64 等价且输出一致"));

// 只读角色：所有动作按钮必须渲染为 disabled
global.MF.canWrite = () => false;
e = el();
FrmLock.renderFrameCards(e, board.frames);
const btns = e._h.match(/<button[^>]*data-act[^>]*>/g) || [];
check("observer 视角所有帧卡片按钮 disabled（" + btns.length + " 个）", btns.length > 0 && btns.every((b) => b.includes("disabled")));
e = el();
FrmLock.renderArchiveCards(e, board.archives);
const abtns = e._h.match(/<button[^>]*data-act[^>]*>/g) || [];
check("observer 视角所有归档按钮 disabled（" + abtns.length + " 个）", abtns.every((b) => b.includes("disabled")));

console.log("\nRENDER_SMOKE=" + (failures === 0 ? "PASS" : "FAIL(" + failures + ")"));
process.exit(failures === 0 ? 0 : 1);

/* 礼物素材生产台 · 前端
 * 两种模式，同一套界面：
 *   live   —— 本地运行 server.py 时，读写 api/*，可真实调用火山方舟生成
 *   replay —— 静态托管（GitHub Pages 等）时，读取 data/bootstrap.json，回放真实运行记录
 */
{
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const S = { mode: null, boot: null, sel: null, filter: "all", view: "produce", replay: null, poll: null, preset: null, tier: "High", btier: "High", zone: true, open: new Set(), openFor: null };

/* ---------- 文案：把内部代码翻译成人话 ---------- */
const ERR = {
  ERR_BACKGROUND_NOT_PURE_BLACK: "背景不是纯黑，没法干净地抠出礼物",
  ERR_CULTURAL_INACCURATE: "当地文化元素画得不对",
  ERR_CULTURAL_REDLINE_VIOLATION: "出现了禁用的宗教或文化符号",
  ERR_CULTURAL_GEOMETRY_CONFLICT: "文化元素和造型要求互相冲突",
  ERR_BORDER_CLIPPED: "主体被画面边缘切掉了",
  ERR_GEOMETRY_CLIPPING: "主体被画面边缘切掉了",
  ERR_PANEL_ICON_UNREADABLE: "缩成 48px 小图标后看不清",
  ERR_ICON_UNREADABLE: "缩成 48px 小图标后看不清",
  ERR_PK_FACE_ZONE_OCCLUSION: "挡住了 PK 主播的脸",
  ERR_SAFEZONE_TOP_HOST_INTRUSION: "挡住了顶部主播信息栏",
  ERR_SAFEZONE_BOTTOM_CHAT_INTRUSION: "挡住了底部评论区",
  ERR_SAFEZONE_RIGHT_UI_INTRUSION: "挡住了右侧按钮",
  ERR_SCENE_HEIGHT_OUT_OF_RANGE: "礼物场景太高或太矮",
  ERR_STYLE_NONCOMPLIANT: "画风不符合要求",
  ERR_TOP_FEATHER_MISSING: "顶部没有留出渐隐过渡",
  ERR_UNRECOGNIZABLE_SCATTERED: "散成好几块，认不出是什么",
};
const errText = (c) => ERR[c] || (c && c !== "NONE" ? c : "");
const TRIP = {
  RULE_1_MAX_RETRIES_REACHED: "试了 3 次仍未通过",
  RULE_2_DUPLICATE_ERROR_FINGERPRINT: "同一个问题连续出现 2 次",
  RULE_2_DUPLICATE_ROOT_CAUSE_CATEGORY: "同一类问题连续出现 2 次",
  RULE_2_PHASH_DUPLICATE: "新图和上一张几乎一样，说明在原地打转",
  RULE_3_SINGLE_ASSET_TIMEOUT: "单个礼物耗时超过 300 秒预算",
  RULE_3_BUDGET_INSUFFICIENT_PRECHECK: "剩余时间不够再跑一轮，开跑前就停",
  RULE_4_REGIONAL_AVALANCHE: "同一地区熔断 3 次，整个地区暂停",
};
const RULES = [
  { n: 1, t: "最多试 3 次", d: "第 3 次还不过，就停" },
  { n: 2, t: "原地打转就停", d: "同一个问题出现 2 次，或新图和上一张几乎一样" },
  { n: 3, t: "单个礼物 300 秒", d: "每轮开跑前先估算，时间不够就不跑" },
  { n: 4, t: "地区级保护", d: "同一地区熔断 3 次，暂停整个地区" },
];
const TIER = { High: "大礼物", Mid: "中档礼物", Micro: "小礼物" };
const MODE_TXT = { unified_micro_scene: "完整小场景（下半屏）", isolated_icon: "单个图标" };
const DLQ_ST = { PENDING_HUMAN: ["待处理", "bad"], DESIGNER_ASSIGNED: ["设计师处理中", "warn"], RESOLVED_APPROVED: ["已人工修复", "ok"], REJECTED_ARCHIVED: ["已作废", ""] };
const GAP_ST = ["GAP_LOGGED", "DATA_CURATED", "CANARY_PASSED"];
const GAP_TXT = ["已记录缺口", "数据已补齐", "试跑通过"];
const BRK = { CLOSED: ["正常生产", "ok"], OPEN: ["已熔断，等人处理", "bad"], HALF_OPEN: ["试跑 1 单中", "warn"] };
const NODE = { queued: "排队", agent1: "Agent 1", agent2: "Agent 2", agent3: "Agent 3", breaker: "断路器", agent4: "Agent 4", done: "完成", human: "转人工" };

/* ---------- 工具 ---------- */
function media(u) {
  if (!u) return "";
  u = String(u).replace(/\\/g, "/");
  if (u.startsWith("/media/")) return u.slice(1);
  if (u.startsWith("assets/platform_runs/")) return "media/platform_runs/" + u.slice(21);
  if (u.startsWith("assets/")) return "media/assets/" + u.slice(7);
  return u;
}
const tryImg = (a) => media(a?.generation_meta?.raw_url || a?.generation_meta?.local_path);
function verdict(r) {
  if (r.status === "queued") return { k: "run", t: "排队中", f: "run" };
  if (r.status === "running") return { k: "run", t: "生产中", f: "run" };
  if (r.status === "held") return { k: "warn", t: "地区已熔断 · 暂停", f: "stop" };
  if (r.status === "failed") return { k: "bad", t: "运行出错", f: "stop" };
  const ds = r.final_bundle?.delivery_status;
  const n = (r.attempts || []).length;
  if (ds === "PASSED_PRODUCTION") return n > 1 ? { k: "ok", t: `第 ${n} 轮通过`, f: "retry" } : { k: "ok", t: "一次通过", f: "pass" };
  return { k: "bad", t: "熔断 · 转人工", f: "stop" };
}
function cover(r) {
  const fb = r.final_bundle;
  if (fb?.alpha_url) return media(fb.alpha_url);
  const a = (r.attempts || []).slice(-1)[0];
  return tryImg(a) || "";
}
function regionName(r) {
  return r.cultural_brief?.region_name || S.boot?.region_breakers?.[r.region_code]?.region_name || r.region_code || "识别中";
}
const pct = (v) => (v == null || isNaN(v) ? "—" : (v * 100).toFixed(1) + "%");
const sec = (v) => (v == null ? "—" : `${Number(v).toFixed(v >= 100 ? 0 : 1)} 秒`);
function toast(t) {
  const el = $("#toast");
  el.textContent = t;
  el.classList.add("show");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.remove("show"), 2600);
}
async function api(path, body) {
  const res = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(j.error || `请求失败 ${res.status}`);
  return j;
}
const runById = (id) => S.boot.runs.find((r) => r.run_id === id);

/* ---------- 启动 ---------- */
async function boot() {
  try {
    if (window.STATIC_DEMO) throw 0;
    const j = await api("api/bootstrap");
    if (!j.runs) throw 0;
    S.mode = "live";
    S.boot = j;
  } catch {
    try {
      const res = await fetch("data/bootstrap.json");
      S.boot = await res.json();
      S.mode = "replay";
    } catch {
      $("#detail").innerHTML = `<div class="empty">数据没有加载出来。请用 <code>./start_platform.sh</code> 启动，或通过网页地址打开。</div>`;
      return;
    }
  }
  const pill = $("#modePill");
  pill.className = "mode " + S.mode;
  if (S.mode === "live") {
    pill.textContent = S.boot.models?.ark_configured ? "本地 · 可实时生成" : "本地 · 未配置模型 Key";
  } else {
    pill.textContent = "在线演示 · 真实记录回放";
    const b = $("#modeBanner");
    b.hidden = false;
    b.innerHTML = `在线演示版：列表里是<b>真实跑过的记录</b>，可以回放；这里不实时生成新图（本地运行平台才会调用模型，见「怎么运作」）。`;
    $("#modeField").hidden = true;
    $("#bModeField").hidden = true;
  }
  S.sel = S.boot.runs[0]?.run_id;
  renderPresets();
  renderAbout();
  route();
  renderHumanCount();
}

/* ---------- 路由 ---------- */
function route() {
  const h = location.hash.replace("#", "");
  S.view = ["produce", "human", "about"].includes(h) ? h : "produce";
  for (const v of ["produce", "human", "about"]) $("#v-" + v).hidden = v !== S.view;
  $$("#tabs a").forEach((a) => a.classList.toggle("on", a.dataset.v === S.view));
  if (S.view === "produce") { renderList(); renderDetail(); }
  if (S.view === "human") renderHuman();
}
window.addEventListener("hashchange", route);

/* ---------- 列表 ---------- */
function batchOf(id) { return (S.boot.batches || []).find((b) => b.batch_id === id); }
function groupOf(r) {
  if (r.batch_id && batchOf(r.batch_id)) return "b:" + r.batch_id;
  if (r.source === "historical_run4_archive") return "历史证据";
  return "平台上跑过的单子";
}
function batchStats(b) {
  const rs = ((b && b.run_ids) || []).map(runById).filter(Boolean);
  const c = { total: rs.length, ok: 0, human: 0, held: 0, run: 0, sec: 0 };
  for (const r of rs) {
    const v = verdict(r);
    c.sec += Number(r.total_elapsed_sec) || 0;
    if (v.k === "ok") c.ok++;
    else if (r.status === "held") c.held++;
    else if (v.k === "run") c.run++;
    else c.human++;
  }
  return c;
}
const statsText = (st) => `${st.total} 单 · 通过 ${st.ok}${st.human ? ` · 转人工 ${st.human}` : ""}${st.held ? ` · 暂停 ${st.held}` : ""}${st.run ? ` · 进行中 ${st.run}` : ""}`;
function runBtn(r, inBatch) {
  const v = verdict(r);
  return `<button class="run ${r.run_id === S.sel ? "on" : ""}${inBatch ? " in-batch" : ""}" data-id="${esc(r.run_id)}">
      <span class="th" style="background-image:url('${esc(cover(r))}')">${inBatch ? `<i class="idx">${esc(r.batch_index)}</i>` : ""}</span>
      <span><b>${esc(r.display_title || "未命名礼物")}</b>
      <span class="meta"><span class="tag ${v.k}"><i></i>${esc(v.t)}</span>${esc(TIER[r.gift_tier] || "")}</span></span>
    </button>`;
}
function renderList() {
  const runs = S.boot.runs.filter((r) => S.filter === "all" || verdict(r).f === S.filter);
  const groups = [], at = {};
  for (const r of runs) {
    const g = groupOf(r);
    if (!(g in at)) { at[g] = groups.length; groups.push({ g, items: [] }); }
    groups[at[g]].items.push(r);
  }
  let html = "";
  for (const { g, items } of groups) {
    const isB = g.startsWith("b:");
    if (isB) {
      const b = batchOf(g.slice(2));
      items.sort((x, y) => (x.batch_index || 0) - (y.batch_index || 0));
      html += `<button class="batch-h ${S.sel === "batch:" + b.batch_id ? "on" : ""}" data-batch="${esc(b.batch_id)}"><b>${esc(b.title || "批量下单")}</b><span>${esc(statsText(batchStats(b)))}</span></button>`;
    } else html += `<div class="group-h">${esc(g)}</div>`;
    for (const r of items) html += runBtn(r, isB);
  }
  $("#runList").innerHTML = html || `<div class="empty">这个筛选下没有单子</div>`;
}
$("#runList").addEventListener("click", (e) => {
  const bh = e.target.closest(".batch-h");
  const b = bh || e.target.closest(".run");
  if (!b) return;
  stopReplay();
  S.sel = bh ? "batch:" + bh.dataset.batch : b.dataset.id;
  renderList();
  renderDetail();
  if (innerWidth < 1100) $("#detail").scrollIntoView({ behavior: "smooth" });
});
$("#sideFilter").addEventListener("click", (e) => {
  const c = e.target.closest(".chip");
  if (!c) return;
  S.filter = c.dataset.f;
  $$("#sideFilter .chip").forEach((x) => x.classList.toggle("on", x === c));
  renderList();
});

/* ---------- 详情 ---------- */
function stepStates(r, upto) {
  // 返回 5 个节点的状态：done / fail / warn / now / ""
  const st = { agent1: "", agent2: "", agent3: "", breaker: "", agent4: "" };
  if (upto) { // 回放或实时进行中
    const order = ["agent1", "agent2", "agent3", "breaker", "agent4"];
    const i = order.indexOf(upto.node === "human" ? "breaker" : upto.node);
    order.forEach((k, j) => (st[k] = j < i ? "done" : j === i ? "now" : ""));
    if (upto.node === "done") order.forEach((k) => (st[k] = "done"));
    if (upto.node === "human") { st.breaker = "fail"; st.agent4 = ""; }
    return st;
  }
  const at = r.attempts || [];
  const v = verdict(r);
  st.agent1 = r.cultural_brief ? "done" : "";
  st.agent2 = at.length ? (at.some((a) => a.render_command?.compliance_status?.startsWith("INTERCEPT")) ? "warn" : "done") : "";
  st.agent3 = at.length ? (at.some((a) => a.quality_report?.decision === "FAIL") ? "warn" : "done") : "";
  st.breaker = r.circuit_breaker?.tripped ? "fail" : at.length ? "done" : "";
  st.agent4 = v.k === "ok" ? "done" : v.k === "warn" ? "warn" : "";
  return st;
}
function stepsHTML(r, upto) {
  const st = stepStates(r, upto);
  const at = r.attempts || [];
  const fails = at.filter((a) => a.quality_report?.decision === "FAIL").length;
  const ic = at.filter((a) => a.render_command?.compliance_status?.startsWith("INTERCEPT")).length;
  const sub = {
    agent1: "读懂需求，查当地文化",
    agent2: ic ? `拦下违规元素并改写` : "写生图指令并出图",
    agent3: at.length ? `${at.length} 轮，${fails} 次没过` : "AI 看图 + 量像素",
    breaker: r.circuit_breaker?.tripped ? "已停止重试" : "判断还要不要重试",
    agent4: st.agent4 === "done" ? "透明素材 + 48px 图标" : "抠图、做小图标",
  };
  const name = { agent1: "文化策划", agent2: "生成", agent3: "质检", breaker: "断路器", agent4: "打包交付" };
  const k = { agent1: "AGENT 1", agent2: "AGENT 2", agent3: "AGENT 3", breaker: "止损", agent4: "AGENT 4" };
  const lbl = { done: "✓ ", fail: "✕ ", warn: "! ", now: "● ", "": "" };
  return `<div class="steps">${Object.keys(name).map((n) => `<a class="st ${st[n]}" href="#produce" data-jump="s-${n}"><span class="k">${lbl[st[n]]}${k[n]}</span><b>${name[n]}</b><small>${esc(upto ? "" : sub[n])}</small></a>`).join("")}</div>`;
}
$("#detail").addEventListener("click", (e) => {
  const j = e.target.closest("[data-jump]");
  if (j) {
    e.preventDefault();
    const id = j.dataset.jump === "s-agent3" ? "s-agent2" : j.dataset.jump;
    const el = document.getElementById(id);
    if (el && el.tagName === "DETAILS") { el.open = true; S.open.add(id); }
    el?.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  const z = e.target.closest("[data-zoom]");
  if (z) { openLB(z.dataset.zoom, z.dataset.cap || ""); return; }
  const act = e.target.closest("[data-act]");
  if (!act) return;
  const r = runById(S.sel);
  if (act.dataset.act === "replay") startReplay(r);
  if (act.dataset.act === "zone") { S.zone = !S.zone; renderDetail(); }
  if (act.dataset.act === "tohuman") location.hash = "#human";
  if (act.dataset.act === "skip") finishReplay();
  if (act.dataset.act === "json") downloadJSON(r);
});

$("#detail").addEventListener("toggle", (e) => {
  const d = e.target;
  if (!d.classList || !d.classList.contains("fold")) return;
  if (d.open) S.open.add(d.id); else S.open.delete(d.id);
}, true);

function renderBatch(id) {
  const b = batchOf(id);
  const box = $("#detail");
  if (!b) { box.innerHTML = `<div class="empty">找不到这一批。</div>`; return; }
  const st = batchStats(b);
  const done = st.total - st.run;
  const rs = (b.run_ids || []).map(runById).filter(Boolean).sort((x, y) => (x.batch_index || 0) - (y.batch_index || 0));
  const cli = b.source === "cli";
  const rows = rs.map((r) => {
    const v = verdict(r);
    return `<tr data-open="${esc(r.run_id)}" tabindex="0"><td class="num">${esc(r.batch_index)}</td>
      <td><span class="bt-name"><span class="bt-th" style="background-image:url('${esc(cover(r))}')"></span>${esc(r.display_title || "未命名礼物")}</span></td>
      <td>${esc(regionName(r))}</td><td><span class="tag ${v.k}"><i></i>${esc(v.t)}</span></td>
      <td class="num">${esc((r.attempts || []).length || "—")}</td><td class="num">${r.total_elapsed_sec ? esc(sec(r.total_elapsed_sec)) : "—"}</td></tr>`;
  }).join("");
  box.innerHTML = `<div class="d-head"><div class="grow"><h1>${esc(b.title || "批量下单")}</h1>
    <div class="d-meta"><span class="tag">${esc(statsText(st))}</span>
    <span class="tag">${cli ? "命令行按清单逐单执行" : "同时最多 2 单，其余排队"}</span>
    ${st.sec ? `<span class="tag num">各单用时合计 ${esc(sec(st.sec))}</span>` : ""}</div></div></div>
    <div class="bprog" aria-label="完成进度"><i style="width:${st.total ? Math.round((done / st.total) * 100) : 0}%"></i></div>
    <section class="sec"><div class="sec-h"><h2>这一批的每一单</h2><span class="who">点一行查看这一单的 4 个 Agent</span></div>
    <div class="tbl-wrap"><table class="btable"><thead><tr><th>#</th><th>礼物</th><th>地区</th><th>结果</th><th>轮数</th><th>用时</th></tr></thead><tbody>${rows}</tbody></table></div>
    <p class="muted" style="margin-top:12px">每一单都单独走 4 个 Agent 和断路器，互不影响；某个地区熔断后，同一批里这个地区剩下的单自动暂停、不消耗算力。${cli ? "这一批是命令行管线 <code>python3 src/pipeline.py</code> 按同一张任务清单跑出来的。" : ""}</p></section>`;
}
function openFromRow(tr) {
  S.sel = tr.dataset.open;
  renderList();
  renderDetail();
}
$("#detail").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-open]"); if (tr) openFromRow(tr); });
$("#detail").addEventListener("keydown", (e) => { const tr = e.target.closest("tr[data-open]"); if (tr && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openFromRow(tr); } });

function renderDetail() {
  if (String(S.sel || "").startsWith("batch:")) return renderBatch(S.sel.slice(6));
  const r = runById(S.sel);
  const box = $("#detail");
  if (!r) { box.innerHTML = `<div class="empty">左侧选一个单子，或者新建一个任务。</div>`; return; }
  const v = verdict(r);
  const running = v.k === "run";
  const rp = S.replay && S.replay.id === r.run_id ? S.replay : null;
  let h = `<div class="d-head"><div class="grow">
    <h1>${esc(r.display_title || "未命名礼物")}</h1>
    <div class="d-meta"><span class="tag ${v.k}"><i></i>${esc(v.t)}</span>
      <span class="tag">${esc(regionName(r))}</span>
      <span class="tag">${esc(TIER[r.gift_tier] || r.gift_tier || "")}</span>
      ${r.total_elapsed_sec ? `<span class="tag num">总用时 ${esc(sec(r.total_elapsed_sec))}</span>` : ""}
      ${r.execution_mode === "breaker_drill" ? `<span class="tag warn">演练</span>` : ""}
    </div></div>
    <div class="d-actions">${!running && !rp ? `<button class="btn" data-act="replay">▶ 回放生产过程</button>` : ""}</div></div>`;
  if (r.human_revision_feedback) h += `<div class="note info">这是在上一版基础上按人工意见修改的第 ${esc(r.revision_number)} 版。修改意见：${esc(r.human_revision_feedback)}</div>`;

  if (rp) { box.innerHTML = h + stepsHTML(r, rp.cur) + progressHTML(r, rp); return; }
  if (S.openFor !== r.run_id) { S.open = new Set(); S.openFor = r.run_id; }
  S.allOpen = running; // while a run is in progress every step stays open
  if (!running) h += resultHTML(r);
  if (running) h += stepsHTML(r, { node: r.stage }) + liveProgressHTML(r);
  else h += `<div class="proc-h"><b>生产过程</b><span>4 步都已折叠，点开任意一步看细节</span></div>`;
  h += secA1(r) + secTries(r) + secBreaker(r) + secDeliver(r);
  box.innerHTML = h;
}

/* 结果卡：先给结论和成品，过程细节折叠在下面 */
function resultHTML(r) {
  const v = verdict(r);
  const at = r.attempts || [];
  const fb = r.final_bundle;
  const ok = fb && v.k !== "bad";
  const last = at.slice(-1)[0];
  const img = ok ? media(fb.alpha_url) : last ? tryImg(last) : "";
  const sz = last?.quality_report?.safe_zone_audit || {};
  const cb = r.circuit_breaker || {};
  const fails = at.filter((a) => a.quality_report?.decision === "FAIL").length;
  let say = r.history_note || "";
  if (!say) {
    if (ok) say = fails ? `前 ${fails} 轮没过质检，带着修改意见重试后通过，已打包成透明素材和 48px 图标。` : "第 1 轮就通过质检，已打包成透明素材和 48px 图标。";
    else if (r.status === "held") say = "这个地区已经熔断，这一单没有开始生产，也没有消耗算力。";
    else if (cb.tripped) say = `断路器停止重试（${TRIP[cb.trip_rule] || cb.trip_rule}），这一单不自动交付，已转人工。`;
  }
  const facts = ok
    ? [[pct(sz.pk_face_opaque_intrusion), "主播脸部被挡"], [pct(sz.top_host_ui_intrusion), "顶部信息栏被挡"], [pct(sz.scene_height_ratio ?? fb.viewport_9x16_anchor?.height_ratio), "礼物占屏幕高度"]]
    : [[String(at.length || 0), "生成轮数"], [r.total_elapsed_sec ? sec(r.total_elapsed_sec) : "—", "总用时"], [cb.tripped ? "已熔断" : "—", "断路器"]];
  return `<div class="result ${ok ? "ok" : v.k}">
    ${img ? `<button class="r-img ${ok ? "alpha" : ""}" style="background-image:url('${esc(img)}')" data-zoom="${esc(img)}" data-cap="${ok ? "交付的透明底礼物" : "最后一轮生成图（未交付）"}" aria-label="放大成品图">${ok ? "" : `<span class="stamp">未交付</span>`}</button>` : ""}
    <div class="r-body">
      <div class="r-k">${ok ? "结果 · 已交付" : r.status === "held" ? "结果 · 暂停" : "结果 · 转人工"}</div>
      <p class="r-say">${esc(say)}</p>
      <div class="r-facts">${facts.map(([n, t]) => `<div><b class="num">${esc(n)}</b><span>${esc(t)}</span></div>`).join("")}</div>
      <div class="r-act">${ok ? `<button class="btn sm" data-jump="s-agent4">看 9:16 手机验收 →</button>` : `<button class="btn sm dark" data-act="tohuman">去人工处理 →</button>`}</div>
    </div></div>`;
}

/* 折叠的一节：标题行上写一句摘要，点开才看细节 */
function fold(id, title, who, sum, body) {
  const open = S.allOpen || S.open.has(id);
  return `<details class="sec fold" id="${id}"${open ? " open" : ""}><summary class="sec-h"><h2>${title}</h2><span class="sum">${esc(sum)}</span><span class="who">${esc(who)}</span><span class="chev" aria-hidden="true"></span></summary>${body}</details>`;
}

function rawJSON(label, obj) {
  if (!obj) return "";
  return `<details class="raw"><summary>${esc(label)}</summary><pre>${esc(JSON.stringify(obj, null, 2))}</pre></details>`;
}

function secA1(r) {
  const b = r.cultural_brief;
  if (!b) return "";
  const pal = b.color_palette || {};
  const sw = ["primary", "secondary", "accent"].filter((k) => pal[k]).map((k) => `<span class="sw"><i style="background:${esc(pal[k])}"></i>${esc(pal[k])}</span>`).join("");
  const sumA1 = `${b.region_name || ""} · 可用元素 ${(b.motif_whitelist || []).length} 个 · 禁用 ${(b.forbidden_motifs || []).length} 个`;
  return fold("s-agent1", "① 读懂需求", "Agent 1 · 文化策划", sumA1, `
  <div class="io"><div class="box"><h4>输入：运营写的需求</h4><div class="quote">“${esc(String(r.raw_idea || b.raw_idea || "").split(" | ")[0])}”</div></div>
  <div class="box"><h4>输出：给 Agent 2 的文化简报</h4><dl class="kv">
    <dt>地区</dt><dd>${esc(b.region_name || "")}${b.country_or_locale ? `（${esc(b.country_or_locale)}）` : ""}</dd>
    ${b.render_mode ? `<dt>画面形式</dt><dd>${esc(MODE_TXT[b.render_mode] || b.render_mode)}</dd>` : ""}
    <dt>可以用</dt><dd><div class="pills">${(b.motif_whitelist || []).map((m) => `<span class="pill">${esc(m)}</span>`).join("")}</div></dd>
    <dt>不能出现</dt><dd><div class="pills">${(b.forbidden_motifs || []).map((m) => `<span class="pill no">${esc(m)}</span>`).join("")}</div></dd>
    ${sw ? `<dt>配色</dt><dd>${sw}</dd>` : ""}
    ${b.required_exact_script ? `<dt>必须准确的文字</dt><dd>${esc(b.required_exact_script)}</dd>` : ""}
  </dl></div></div>${rawJSON("查看完整文化简报 JSON", b)}`);
}

function secTries(r) {
  const at = r.attempts || [];
  if (!at.length) return "";
  const cards = at.map((a) => {
    const q = a.quality_report || {};
    const rc = a.render_command || {};
    const pass = q.decision === "PASS";
    const vl = q.vlm_audit || {};
    const defects = vl.detected_defects || [];
    const ocr = q.blind_ocr_audit;
    const ic = rc.violation_intercepted || [];
    const img = tryImg(a);
    const t = a.generation_meta?.elapsed_sec;
    return `<article class="try ${pass ? "pass" : "fail"}">
      <button class="img" style="background-image:url('${esc(img)}')" data-zoom="${esc(img)}" data-cap="第 ${a.attempt_index} 轮生成图" aria-label="放大第 ${a.attempt_index} 轮生成图"></button>
      <div class="bd">
        <div class="row"><b>第 ${esc(a.attempt_index)} 轮</b><span class="tag ${pass ? "ok" : "bad"}"><i></i>${pass ? "质检通过" : "没通过"}</span></div>
        ${ic.length ? `<div class="fix redline"><h5>Agent 2 拦下并改写</h5><ul>${ic.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>` : ""}
        ${!pass ? `<div><h5>问题</h5>${esc(errText(q.error_code))}</div>` : ""}
        <div class="row"><span class="muted num">生图 ${esc(sec(t))}</span></div>
        <details class="raw more-d"><summary>质检细节和修改意见</summary>
        ${defects.length ? `<div><h5>质检看到的</h5><ul>${defects.slice(0, 3).map((d) => `<li>${esc(d)}</li>`).join("")}</ul></div>` : ""}
        ${ocr && ocr.ocr_text ? `<div><h5>文字核对</h5>${esc(ocr.ocr_text)}</div>` : ""}
        ${!pass && vl.repair_instruction ? `<div class="fix"><h5>带给下一轮的修改意见</h5>${esc(vl.repair_instruction)}</div>` : ""}
        ${!defects.length && !(ocr && ocr.ocr_text) && !(!pass && vl.repair_instruction) ? `<div class="muted">没有额外问题。</div>` : ""}
        </details>
        ${rawJSON("生图指令 JSON（Agent 2 输出）", rc)}${rawJSON("质检报告 JSON（Agent 3 输出）", q)}
      </div></article>`;
  }).join("");
  const nf = at.filter((a) => a.quality_report?.decision !== "PASS").length;
  const nic = at.some((a) => (a.render_command?.violation_intercepted || []).length);
  const sumT = `${at.length} 轮，${nf ? `${nf} 次没过` : "全部通过"}${nic ? "；拦下了违规元素" : ""}`;
  return fold("s-agent2", "② 生成和质检", "Agent 2 写指令并出图 → Agent 3 看图、量像素", sumT, `
    <div class="tries">${cards}</div>`);
}

function secBreaker(r) {
  const at = r.attempts || [];
  if (!at.length) return "";
  const cb = r.circuit_breaker || {};
  const hit = cb.tripped ? Number(String(cb.trip_rule).match(/RULE_(\d)/)?.[1]) : 0;
  const tl = at.map((a) => {
    const be = a.breaker_eval || {};
    const pass = a.quality_report?.decision === "PASS";
    let t, k;
    if (pass) { t = "质检通过，进入打包"; k = "ok"; }
    else if (be.tripped) { t = `熔断：${TRIP[be.trip_rule] || be.trip_rule}`; k = "bad"; }
    else { t = `没过，带着修改意见再试（${a.attempt_index}/3）`; k = "warn"; }
    return `<li><span class="n">第 ${esc(a.attempt_index)} 轮后</span><span class="tag ${k}"><i></i>${esc(t)}</span></li>`;
  }).join("");
  const sumB = cb.tripped ? `熔断：${TRIP[cb.trip_rule] || cb.trip_rule}` : "没有触发熔断";
  return fold("s-breaker", "③ 断路器", "每轮质检后判断：继续重试，还是停下来交给人", sumB, `
    <div class="rules">${RULES.map((x) => `<div class="rule ${hit === x.n ? "hit" : ""}"><b>${x.n}. ${esc(x.t)}</b>${esc(x.d)}</div>`).join("")}</div>
    <ul class="timeline">${tl}</ul>
    ${cb.tripped && cb.reason ? `<div class="note" style="margin-top:12px">${esc(cb.reason)}</div>` : ""}`);
}

function secDeliver(r) {
  const fb = r.final_bundle;
  const v = verdict(r);
  if (!fb || v.k === "bad") {
    if (r.status === "held") return fold("s-agent4", "④ 交付", "", "这一单暂停了", `
      <div class="no-deliver one"><div><p>这一单所在的地区已经熔断，所以它<b>没有开始生产</b>，也没有消耗算力。</p>
      <p>等这个地区补齐数据、试跑 1 单通过后，再重新提交即可。</p>
      <button class="btn dark" data-act="tohuman">去看地区状态 →</button></div></div>`);
    if (!r.attempts?.length) return "";
    const lastImg = tryImg(r.attempts.slice(-1)[0]);
    return fold("s-agent4", "④ 交付", "", "没有自动交付，已转人工", `
      <div class="no-deliver">${lastImg ? `<div class="rejected"><img src="${esc(lastImg)}" alt="最后一轮生成图"><div class="stamp">最后一轮没过质检 · 不交付</div></div>` : "<div></div>"}
      <div><p>断路器停下后，这一单<b>不会自动交付任何图</b>，直接转给人：</p>
      <ol class="mini-steps"><li>设计师接手这一单，修图或重做；失败的图和每一轮的问题一起交过去。</li>
      <li>系统自动记录这个地区缺什么数据（模型反复画不对的东西）。</li>
      <li>补齐数据、微调模型后试跑 1 单，通过才恢复这个地区的自动生产。</li></ol>
      <button class="btn dark" data-act="tohuman">去人工处理 →</button></div></div>`);
  }
  const last = (r.attempts || []).slice(-1)[0] || {};
  const sz = last.quality_report?.safe_zone_audit || {};
  const ib = fb.panel_icon_bundle || {};
  const ra = ib.readability_audit || {};
  const alpha = media(fb.alpha_url);
  const i48 = media(fb.panel_icon_48_url);
  const chats = (r.chat_samples || []).slice(0, 3);
  const dl = (u, t) => (u ? `<a class="btn sm" href="${esc(media(u))}" ${S.mode === "live" ? "" : "download"} target="_blank" rel="noopener">${esc(t)}</a>` : "");
  const host = `<svg viewBox="0 0 100 80" aria-hidden="true"><circle cx="50" cy="30" r="18" fill="#fff"/><path d="M14 80c4-22 20-32 36-32s32 10 36 32z" fill="#fff"/></svg>`;
  const sumD = `9:16 验收：脸部被挡 ${pct(sz.pk_face_opaque_intrusion)} · 顶部被挡 ${pct(sz.top_host_ui_intrusion)}；透明素材 + 48px 图标`;
  return fold("s-agent4", "④ 打包交付", "Agent 4 · 抠图、顶部渐隐、48px 托盘图标", sumD, `
  <div class="deliver"><div>
    <div class="phone" aria-label="9:16 直播间模拟画面">
      <div class="ui-top"><span class="av"></span><span>主播昵称</span><span class="live">LIVE</span></div>
      <div class="hosts"><div class="host">${host}</div><div class="host">${host}</div></div>
      <div class="pkbar"><i></i><i></i></div>
      <div class="gift" style="background-image:url('${esc(alpha)}')"></div>
      <div class="chat">${chats.map((c) => `<span>${esc(c.user)}: ${esc(c.text)}</span>`).join("")}</div>
      <span class="mock">模拟画面</span>
      ${S.zone ? `<div class="zone"><span>主播脸部区 · 被挡 ${esc(pct(sz.pk_face_opaque_intrusion))}</span></div><div class="giftline"><span>礼物从这里开始</span></div>` : ""}
    </div>
    <div class="ph-ctrl"><button class="btn sm" data-act="zone">${S.zone ? "隐藏" : "显示"}安全区</button>
      <button class="btn sm" data-zoom="${esc(media(fb.raw_url))}" data-cap="抠图前的原图">看原图</button></div>
  </div>
  <div>
    <div class="metrics">
      <div class="metric"><b class="num">${esc(pct(sz.pk_face_opaque_intrusion))}</b><span>PK 主播脸部区被挡住</span></div>
      <div class="metric"><b class="num">${esc(pct(sz.top_host_ui_intrusion))}</b><span>顶部信息栏被挡住</span></div>
      <div class="metric"><b class="num">${esc(pct(sz.scene_height_ratio ?? fb.viewport_9x16_anchor?.height_ratio))}</b><span>礼物占屏幕高度</span></div>
    </div>
    <h4 style="margin:0 0 8px">48px 托盘图标（真实大小，深灰托盘底）</h4>
    <div class="tray"><div class="tray-bar">
      <div class="slot me">${i48 ? `<img src="${esc(i48)}" alt="48px 图标">` : "<i></i>"}<span>本礼物</span></div>
      <div class="slot"><i></i><span>其他</span></div><div class="slot"><i></i><span>其他</span></div><div class="slot"><i></i><span>其他</span></div></div>
      ${i48 ? `<div class="zoom"><img src="${esc(i48)}" alt="48px 图标放大 3 倍"></div>` : ""}
      <div class="muted">${ra.readability_score_5 ? `可读性 ${esc(ra.readability_score_5)}/5 · 亮度差 ${esc(Number(ra.contrast_luma_delta || 0).toFixed(0))}` : ""}<br>左边是真实尺寸，右边放大 3 倍看清细节</div></div>
    <h4 style="margin:6px 0 8px">下载交付物${S.mode === "replay" ? "（在线版为压缩预览）" : ""}</h4>
    <div class="dl">${dl(fb.alpha_url, "透明底礼物 PNG")}${dl(fb.raw_url, "原图")}${dl(fb.panel_icon_48_url, "48px 图标")}${dl(fb.panel_icon_url, "图标透明大图")}
      <button class="btn sm" data-act="json">全过程记录 JSON</button></div>
    <p class="muted" style="margin-top:12px">遮挡比例是程序逐像素量出来的；手机里的主播、弹幕和金币定价是模拟画面。</p>
  </div></div>`);
}
function downloadJSON(r) {
  const blob = new Blob([JSON.stringify(r, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${r.run_id}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}

/* ---------- 回放：按真实记录一步步重演 ---------- */
function replayScript(r) {
  const out = [];
  const b = r.cultural_brief || {};
  out.push({ node: "agent1", k: "", t: "读取运营需求，识别地区和节日…", d: 700 });
  out.push({ node: "agent1", k: "ok", t: `识别为「${b.region_name || r.region_code}」，列出 ${(b.motif_whitelist || []).length} 个可用元素、${(b.forbidden_motifs || []).length} 条禁忌`, d: 900 });
  for (const a of r.attempts || []) {
    const rc = a.render_command || {}, q = a.quality_report || {}, be = a.breaker_eval || {};
    const ic = rc.violation_intercepted || [];
    out.push({ node: "agent2", k: "", t: `第 ${a.attempt_index} 轮：写生图指令${a.attempt_index > 1 ? "（带上一轮的修改意见）" : ""}`, d: 600 });
    if (ic.length) out.push({ node: "agent2", k: "warn", t: `拦下 ${ic.length} 个违规元素并改写：${ic.map((x) => x.split(":")[0]).join("；")}`, d: 1100 });
    out.push({ node: "agent2", k: "ok", t: `生图完成（真实用时 ${sec(a.generation_meta?.elapsed_sec)}）`, d: 1300, img: tryImg(a) });
    out.push({ node: "agent3", k: "", t: "质检：AI 看图核对文化元素，程序逐像素量遮挡…", d: 900 });
    if (q.decision === "PASS") out.push({ node: "agent3", k: "ok", t: "质检通过", d: 600 });
    else out.push({ node: "agent3", k: "bad", t: `没通过：${errText(q.error_code)}`, d: 900 });
    if (be.tripped) out.push({ node: "human", k: "bad", t: `断路器熔断：${TRIP[be.trip_rule] || be.trip_rule}`, d: 1000 });
    else if (q.decision !== "PASS") out.push({ node: "breaker", k: "warn", t: `断路器：还能再试，继续（${a.attempt_index}/3）`, d: 700 });
  }
  const v = verdict(r);
  if (v.k === "ok") {
    out.push({ node: "agent4", k: "", t: "打包：抠透明底、顶部渐隐、生成 48px 托盘图标…", d: 900 });
    out.push({ node: "done", k: "ok", t: `完成，可以上线（真实总用时 ${sec(r.total_elapsed_sec)}）`, d: 500 });
  } else {
    if (!r.circuit_breaker?.tripped) out.push({ node: "human", k: "bad", t: "停止自动重试", d: 600 });
    out.push({ node: "human", k: "bad", t: "不自动交付，转人工处理；同时记录这个地区缺什么数据", d: 800 });
  }
  return out;
}
function startReplay(r) {
  if (!r) return;
  stopReplay();
  S.sel = r.run_id;
  S.replay = { id: r.run_id, steps: replayScript(r), i: 0, cur: { node: "agent1" }, shown: [], t0: Date.now() };
  renderList();
  tickReplay();
  $("#detail").scrollIntoView({ behavior: "smooth", block: "start" });
}
async function tickReplay() {
  const rp = S.replay;
  if (!rp) return;
  if (rp.i >= rp.steps.length) { finishReplay(); return; }
  const s = rp.steps[rp.i++];
  rp.cur = s;
  rp.shown.push(s);
  renderDetail();
  rp.timer = setTimeout(tickReplay, matchMedia("(prefers-reduced-motion:reduce)").matches ? 150 : s.d);
}
function stopReplay() { if (S.replay) clearTimeout(S.replay.timer); S.replay = null; }
function finishReplay() { stopReplay(); renderDetail(); toast("回放结束：上面是结果，生产过程的每一步可以点开看"); }
function progressHTML(r, rp) {
  const lastImg = [...rp.shown].reverse().find((s) => s.img)?.img;
  return `<div class="prog"><div class="prog-h"><b>正在回放真实运行记录</b><button class="btn sm" data-act="skip">跳到结果</button></div>
    <div class="io" style="margin-top:10px"><ul class="feed">${rp.shown.map((s) => `<li class="${s.k}"><span class="who">${esc(NODE[s.node] || s.node)}</span><span>${esc(s.t)}</span></li>`).join("")}</ul>
    ${lastImg ? `<button class="try img" style="border-radius:12px;background-image:url('${esc(lastImg)}')" data-zoom="${esc(lastImg)}" aria-label="放大最新生成图"></button>` : `<div class="box muted">生成图会出现在这里</div>`}</div></div>`;
}
function liveProgressHTML(r) {
  const ev = (r.events || []).slice(-14);
  const k = { ok: "ok", warn: "warn", error: "bad" };
  return `<div class="prog"><div class="prog-h"><b>正在生产（真实调用模型，单轮约 30–90 秒）</b><span class="muted">每 1.5 秒刷新</span></div>
    <ul class="feed">${ev.map((e) => `<li class="${k[e.level] || ""}"><span class="who">${esc(NODE[e.node] || e.node)}</span><span>${esc(e.msg)}</span></li>`).join("")}</ul></div>`;
}

/* ---------- 新建任务 ---------- */
function presets() {
  const g = (id) => runById(id);
  const idea = (id, fb) => (String(g(id)?.raw_idea || g(id)?.cultural_brief?.raw_idea || fb).split(" | ")[0]);
  return [
    { id: "jp", t: "京都樱花季", s: "一次通过", run: "run_143031_a9de7e", tier: "High", idea: idea("run_143031_a9de7e", "给日本京都樱花季做一个高价大礼物") },
    { id: "br", t: "巴西狂欢节", s: "第 3 轮才通过", run: "run_213753_d86b6f", tier: "High", idea: idea("run_213753_d86b6f", "给巴西做一个高价礼物") },
    { id: "mena", t: "斋月 + 违规元素", s: "香槟和十字架被拦下改写", run: "v4_case_b_mena_sanitized", tier: "High", idea: idea("v4_case_b_mena_sanitized", "给中东斋月做一个香槟喷泉大舞台，底座镶嵌十字架") },
    { id: "btn", t: "不丹铭文", s: "文字写错，第 2 轮修好", run: "v4_case_c_btn_circuit_breaker", tier: "High", idea: idea("v4_case_c_btn_circuit_breaker", "不丹雪狮与宗喀语祝福铭文"), script: g("v4_case_c_btn_circuit_breaker")?.cultural_brief?.required_exact_script || "" },
    { id: "trip", t: "不丹吉祥八宝", s: "真实熔断，转人工", run: "run4_btn_breaker", tier: "High", idea: idea("run4_btn_breaker", "不丹吉祥八宝徽章"), liveMode: "breaker_drill" },
  ].filter((p) => S.mode === "live" || g(p.run));
}
function renderPresets() {
  $("#presetList").innerHTML = presets().map((p) => `<button type="button" class="preset" data-p="${p.id}"><b>${esc(p.t)}</b><small>${esc(p.s)}</small></button>`).join("");
  $("#submitHint").textContent = S.mode === "live" ? "真实生成一轮约 30–90 秒" : "在线版会回放这个例子的真实记录";
}
$("#presetList").addEventListener("click", (e) => {
  const b = e.target.closest(".preset");
  if (!b) return;
  const p = presets().find((x) => x.id === b.dataset.p);
  S.preset = p;
  $$("#presetList .preset").forEach((x) => x.classList.toggle("on", x === b));
  $("#fIdea").value = p.idea;
  $("#fScript").value = p.script || "";
  $("#fTitle").value = "";
  setTier(p.tier);
  if (S.mode === "live") $("#fMode").value = p.liveMode || "live_ark";
  $("#formNotice").hidden = true;
});
function setTier(t) { S.tier = t; $$("#fTier button").forEach((b) => b.classList.toggle("on", b.dataset.v === t)); }
$("#fTier").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setTier(b.dataset.v); });
function setDrawerTab(t) {
  $$("#drawerTabs button").forEach((b) => b.classList.toggle("on", b.dataset.t === t));
  $("#newForm").hidden = t !== "single";
  $("#batchForm").hidden = t !== "batch";
  $("#drawerTitle").textContent = t === "batch" ? "批量下单" : "新建礼物任务";
}
function openDrawer(t = "single") {
  setDrawerTab(t);
  $("#drawer").classList.add("open"); $("#drawer").setAttribute("aria-hidden", "false"); $("#drawerMask").hidden = false;
  setTimeout(() => (t === "batch" ? $("#bLines") : $("#fIdea")).focus(), 60);
}
function closeDrawer() { $("#drawer").classList.remove("open"); $("#drawer").setAttribute("aria-hidden", "true"); $("#drawerMask").hidden = true; }
$("#btnNew").addEventListener("click", () => openDrawer("single"));
$("#btnBatch").addEventListener("click", () => openDrawer("batch"));
$("#drawerTabs").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setDrawerTab(b.dataset.t); });
const BATCH_SAMPLE = ["日本 | 京都樱花季高价礼物，朱红鸟居和发光的金色纸鹤", "墨西哥 | 亡灵节万寿菊灵兽", "泰国 | 泼水节祥瑞白象圣池", "巴西 | 狂欢节羽毛舞者大礼物", "中东 | 斋月金翼猎隼"].join("\n");
const batchLines = () => $("#bLines").value.split("\n").map((x) => x.trim()).filter((x) => x && !x.startsWith("#"));
function updateBatchCount() {
  const n = batchLines().length;
  $("#bCount").textContent = n;
  $("#btnBatchSubmit").textContent = n ? `开始批量生产（${n} 单）` : "开始批量生产";
}
$("#bLines").addEventListener("input", updateBatchCount);
$("#bSample").addEventListener("click", () => { $("#bLines").value = BATCH_SAMPLE; updateBatchCount(); });
$("#bTier").addEventListener("click", (e) => { const b = e.target.closest("button"); if (!b) return; S.btier = b.dataset.v; $$("#bTier button").forEach((x) => x.classList.toggle("on", x === b)); });
function openBatch(id) { closeDrawer(); S.sel = "batch:" + id; if (location.hash !== "#produce") location.hash = "#produce"; route(); }
$("#batchForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const lines = batchLines();
  const note = $("#batchNotice");
  if (!lines.length) { note.hidden = false; note.textContent = "每行写一单需求，或者点「填入示例」。"; return; }
  if (lines.length > 20) { note.hidden = false; note.textContent = `一次最多 20 单，现在是 ${lines.length} 单。`; return; }
  if (S.mode === "replay") {
    note.hidden = false;
    note.innerHTML = `在线演示版不会调用生图模型（不能把模型 Key 放进公开网页），所以这里不能真的批量生成。<br>可以先看一批真实的：命令行管线按同一张任务清单跑出的 5 个大礼物。<br><button type="button" class="btn sm" id="bOpenCli" style="margin-top:8px">查看这一批 →</button>`;
    $("#bOpenCli").addEventListener("click", () => openBatch("cli_task_list"));
    return;
  }
  const btn = $("#btnBatchSubmit");
  btn.disabled = true;
  try {
    const b = await api("api/batches", { lines, gift_tier: S.btier, execution_mode: $("#bMode").value });
    S.boot = await api("api/bootstrap");
    note.hidden = true;
    $("#bLines").value = "";
    updateBatchCount();
    openBatch(b.batch_id);
    pollBatch(b.batch_id);
    toast(`已提交 ${lines.length} 单，开始排队生产`);
  } catch (err) {
    note.hidden = false;
    note.textContent = "提交失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
});
function pollBatch(id) {
  clearTimeout(S.bpoll);
  S.bpoll = setTimeout(async () => {
    try {
      S.boot = await api("api/bootstrap");
      renderHumanCount();
      if (S.view === "produce") {
        renderList();
        if (S.sel === "batch:" + id || (batchOf(id)?.run_ids || []).includes(S.sel)) renderDetail();
      }
      const st = batchStats(batchOf(id));
      if (st.run) pollBatch(id);
      else toast(`这一批完成：${statsText(st)}`);
    } catch { pollBatch(id); }
  }, 2000);
}
$("#btnCloseDrawer").addEventListener("click", closeDrawer);
$("#drawerMask").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeDrawer(); closeLB(); } });

$("#newForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const idea = $("#fIdea").value.trim();
  const note = $("#formNotice");
  if (!idea) { note.hidden = false; note.textContent = "先写一句话描述想要的礼物，或者从上面选一个例子。"; return; }
  if (S.mode === "replay") {
    if (S.preset && idea === S.preset.idea) {
      closeDrawer();
      location.hash = "#produce";
      startReplay(runById(S.preset.run));
      return;
    }
    note.hidden = false;
    note.innerHTML = "在线演示版不会调用生图模型（不能把模型 Key 放进公开网页）。请从上面选一个例子回放它的真实记录；想实时生成新礼物，请在本地运行平台，方法见「怎么运作」。";
    return;
  }
  const btn = $("#btnSubmit");
  btn.disabled = true;
  try {
    const run = await api("api/runs", {
      raw_idea: idea,
      region_hint: $("#fRegion").value.trim(),
      gift_tier: S.tier,
      gift_coins: Number($("#fCoins").value) || 9999,
      display_title: $("#fTitle").value.trim(),
      required_exact_script: $("#fScript").value.trim(),
      execution_mode: $("#fMode").value,
    });
    S.boot.runs.unshift(run);
    S.sel = run.run_id;
    closeDrawer();
    location.hash = "#produce";
    route();
    pollRun(run.run_id);
    toast("已开始生产");
  } catch (err) {
    note.hidden = false;
    note.textContent = "提交失败：" + err.message;
  } finally {
    btn.disabled = false;
  }
});
function pollRun(id) {
  clearTimeout(S.poll);
  S.poll = setTimeout(async () => {
    try {
      const r = await api("api/runs/" + encodeURIComponent(id));
      const i = S.boot.runs.findIndex((x) => x.run_id === id);
      if (i >= 0) S.boot.runs[i] = r;
      if (S.view === "produce") { renderList(); if (S.sel === id) renderDetail(); }
      if (r.status === "running" || r.status === "queued") pollRun(id);
      else { toast(`「${r.display_title}」${verdict(r).t}`); refreshBoot(); }
    } catch { pollRun(id); }
  }, 1500);
}
async function refreshBoot() {
  if (S.mode !== "live") return;
  try { S.boot = await api("api/bootstrap"); renderHumanCount(); if (S.view === "human") renderHuman(); } catch {}
}

/* ---------- 人工处理 ---------- */
function renderHumanCount() {
  const n = (S.boot.dlq || []).filter((d) => d.status === "PENDING_HUMAN").length;
  const el = $("#humanCount");
  el.hidden = !n;
  el.textContent = n;
}
function renderHuman() {
  const rb = S.boot.region_breakers || {};
  $("#regionGrid").innerHTML = Object.values(rb).map((x) => {
    const [t, k] = BRK[x.state] || [x.state, ""];
    return `<div class="region ${x.state === "OPEN" ? "open" : x.state === "HALF_OPEN" ? "half" : ""}"><b>${esc(x.region_name)}</b><span class="tag ${k}"><i></i>${esc(t)}</span></div>`;
  }).join("");
  const dlq = S.boot.dlq || [];
  $("#dlqSum").textContent = `${dlq.filter((d) => d.status === "PENDING_HUMAN").length} 单待处理`;
  $("#dlqList").innerHTML = dlq.map(dlqCard).join("") || `<div class="empty">没有待处理的单子</div>`;
  const gaps = S.boot.data_gaps || [];
  $("#gapSum").textContent = `${gaps.length} 条`;
  $("#gapList").innerHTML = gaps.map(gapCard).join("") || `<div class="empty">没有缺数据记录</div>`;
}
function dlqCard(d) {
  const [st, k] = DLQ_ST[d.status] || [d.status, ""];
  const fails = (d.failed_image_urls || []).map((u, i) => `<button style="background-image:url('${esc(media(u))}')" data-zoom="${esc(media(u))}" data-cap="第 ${i + 1} 轮失败图"><span>第 ${i + 1} 轮</span></button>`).join("");
  const fix = d.replacement_alpha_url ? `<button style="background-image:url('${esc(media(d.replacement_alpha_url))}')" data-zoom="${esc(media(d.replacement_alpha_url))}"><span>人工修正</span></button>` : "";
  const open = d.status === "PENDING_HUMAN" || d.status === "DESIGNER_ASSIGNED";
  const title = d.display_title || runById(d.run_id)?.display_title || S.boot.runs.find((r) => r.dlq_id === d.dlq_id)?.display_title || String(d.raw_idea || "").slice(0, 40);
  return `<article class="card" data-dlq="${esc(d.dlq_id)}">
    <div class="row" style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start"><h3>${esc(title)}</h3><span class="tag ${k}"><i></i>${esc(st)}</span></div>
    <div class="muted">为什么停：${esc(TRIP[d.trip_rule] || d.trip_rule)} · 试了 ${esc(d.failed_attempts)} 轮${d.source === "platform_breaker_drill" ? " · 演练" : ""}</div>
    <div class="thumbs">${fails}${fix}</div>
    ${open ? `<textarea rows="2" placeholder="处理备注，例如：金鱼要两条、法轮只保留一个" data-notes>${esc(d.human_notes || "")}</textarea>
    <div class="acts">${d.status === "PENDING_HUMAN" ? `<button class="btn sm" data-dact="assign_designer">指派给设计师</button>` : ""}
      <label class="btn sm">上传修正图并通过<input type="file" accept="image/png" hidden data-upload></label>
      <button class="btn sm" data-dact="resolve_approved">已修好，通过</button>
      <button class="btn sm" data-dact="reject_archived">作废</button></div>` : d.human_notes ? `<div class="muted">备注：${esc(d.human_notes)}</div>` : ""}
  </article>`;
}
function gapCard(g) {
  const i = Math.max(0, GAP_ST.indexOf(g.lora_status));
  const rb = S.boot.region_breakers?.[g.region_code];
  return `<article class="card" data-gap="${esc(g.gap_id)}">
    <h3>${esc(rb?.region_name || g.country_or_locale || g.region_code)}</h3>
    <div class="muted">缺的素材（目标补 ${esc(g.curation_target_count)} 张）</div>
    <ul>${(g.missing_visual_concepts || []).slice(0, 4).map((m) => `<li>${esc(m)}</li>`).join("")}</ul>
    <div class="progress3">${GAP_TXT.map((t, j) => `<span class="${j <= i ? "on" : ""}">${t}</span>`).join("")}</div>
    <div class="acts">${i === 0 ? `<button class="btn sm" data-gact="curate">标记数据已补齐</button>` : ""}
      ${i === 1 ? `<button class="btn sm dark" data-gact="canary" ${S.mode === "replay" ? "disabled title=\"需要真实生成，在线版不可用\"" : ""}>试跑 1 单</button>${S.mode === "replay" ? `<span class="muted">试跑要真实生成，在线版不可用</span>` : ""}` : ""}</div>
  </article>`;
}
$("#v-human").addEventListener("click", async (e) => {
  const z = e.target.closest("[data-zoom]");
  if (z) { openLB(z.dataset.zoom, z.dataset.cap || ""); return; }
  const da = e.target.closest("[data-dact]");
  if (da) return dlqAction(da.closest("[data-dlq]"), da.dataset.dact);
  const ga = e.target.closest("[data-gact]");
  if (ga) return gapAction(ga.closest("[data-gap]").dataset.gap, ga.dataset.gact);
});
$("#v-human").addEventListener("change", (e) => {
  const f = e.target.closest("[data-upload]");
  if (!f || !f.files[0]) return;
  const rd = new FileReader();
  rd.onload = () => dlqAction(f.closest("[data-dlq]"), "resolve_approved", rd.result);
  rd.readAsDataURL(f.files[0]);
});
async function dlqAction(card, action, png) {
  const id = card.dataset.dlq;
  const notes = $("[data-notes]", card)?.value || "";
  const item = S.boot.dlq.find((d) => d.dlq_id === id);
  if (S.mode === "live") {
    try { Object.assign(item, await api(`api/dlq/${encodeURIComponent(id)}/action`, { action, human_notes: notes, replacement_png_b64: png || null })); }
    catch (err) { toast("操作失败：" + err.message); return; }
  } else {
    const map = { assign_designer: "DESIGNER_ASSIGNED", resolve_approved: "RESOLVED_APPROVED", reject_archived: "REJECTED_ARCHIVED" };
    item.status = map[action];
    item.human_notes = notes;
    if (png) item.replacement_alpha_url = png;
  }
  toast(S.mode === "live" ? "已更新" : "演示操作：只在你的浏览器里生效，刷新即恢复");
  renderHuman();
  renderHumanCount();
}
async function gapAction(id, act) {
  const g = S.boot.data_gaps.find((x) => x.gap_id === id);
  if (act === "curate") {
    if (S.mode === "live") { try { Object.assign(g, await api(`api/gaps/${encodeURIComponent(id)}/curate`, {})); } catch (err) { return toast(err.message); } }
    else g.lora_status = "DATA_CURATED";
    toast(S.mode === "live" ? "已标记，可以试跑 1 单" : "演示操作：只在你的浏览器里生效");
    renderHuman();
    return;
  }
  if (act === "canary" && S.mode === "live") {
    try {
      const run = await api(`api/regions/${encodeURIComponent(g.region_code)}/canary`, { execution_mode: "live_ark" });
      S.boot.runs.unshift(run);
      S.sel = run.run_id;
      location.hash = "#produce";
      pollRun(run.run_id);
      toast("试跑已开始，通过后这个地区自动恢复生产");
    } catch (err) { toast(err.message); }
  }
}

/* ---------- 说明页 ---------- */
function renderAbout() {
  const m = S.boot.models || {};
  const gc = S.boot.global_coverage_summary || {};
  $("#aboutPage").innerHTML = `<div class="about">
  <h1 class="h1">它是怎么运作的</h1>
  <p class="lead">运营写一句需求，4 个 Agent 接力把它变成能上线的直播礼物素材；中途任何一步不达标就带着修改意见重来，反复不过就停下交给人。</p>
  <h2>4 个 Agent 和它们交接的东西</h2>
  <table class="stack"><thead><tr><th>谁</th><th>拿到什么</th><th>交出什么</th></tr></thead><tbody>
    <tr><td><b>Agent 1 文化策划</b></td><td>运营的一句话需求</td><td>文化简报：地区、可用元素、禁忌、配色</td></tr>
    <tr><td><b>Agent 2 生成</b></td><td>文化简报 + 上一轮的修改意见</td><td>生图指令 JSON（发现违规元素先改写），再调用生图模型出图</td></tr>
    <tr><td><b>Agent 3 质检</b></td><td>生成图 + 文化简报</td><td>质检报告：通过 / 不通过、问题、修改意见</td></tr>
    <tr><td><b>断路器</b></td><td>每一轮的质检结果和耗时</td><td>继续重试，或停下转人工</td></tr>
    <tr><td><b>Agent 4 打包</b></td><td>通过质检的图</td><td>透明底礼物图、48px 托盘图标、验收数据</td></tr>
  </tbody></table>
  <h2>哪些是真的，哪些是模拟的</h2>
  <table class="stack"><thead><tr><th>内容</th><th>情况</th></tr></thead><tbody>
    <tr><td>生成图、质检结论、遮挡比例、耗时</td><td>真实运行结果（模型：${esc(m.vlm || "")}、${esc(m.t2i || "")}）</td></tr>
    <tr><td>覆盖 ${esc(gc.total_target_regions || 50)} 个文化大区</td><td>是架构设计；实际跑通的是 ${esc((gc.demo_verified_regions || []).length || 4)} 个代表地区，外加 Agent 1 现场识别的日本、巴西</td></tr>
    <tr><td>手机画面里的主播、弹幕、金币定价</td><td>模拟数据，只用来看礼物放进直播间的效果</td></tr>
    <tr><td>人工处理页的操作、批量下单</td><td>${S.mode === "live" ? "本地版会写入平台状态" : "在线版只在你的浏览器里演示，刷新即恢复"}</td></tr>
  </tbody></table>
  <h2>在本地实时生成</h2>
  <p>需要 Python 3.10 以上和火山方舟的 API Key（写在项目根目录的 <code>.env</code> 里，不要上传）。</p>
  <pre>cd 02_Part2_多Agent礼物管线
./start_platform.sh
# 浏览器打开 http://127.0.0.1:8765</pre>
  <h2>批量生产</h2>
  <p>「批量下单」一次可以提交最多 20 单（每行一单）。同时最多生产 2 单，其余排队；每一单都单独走 4 个 Agent 和断路器。某个地区熔断后，同一批里这个地区剩下的单会自动暂停，不再消耗算力。列表里「命令行批量」那一组，是命令行管线按同一张任务清单一次跑出来的 5 个大礼物。</p>
  </div>`;
}

/* ---------- 大图 ---------- */
function openLB(src, cap) { if (!src) return; $("#lbImg").src = src; $("#lbCap").textContent = cap; $("#lightbox").hidden = false; $("#lbClose").focus(); }
function closeLB() { $("#lightbox").hidden = true; $("#lbImg").src = ""; }
$("#lbClose").addEventListener("click", closeLB);
$("#lightbox").addEventListener("click", (e) => { if (e.target.id === "lightbox") closeLB(); });

boot();
}

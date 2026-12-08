"""审核页（GET /review/{batch_id}）：一个不依赖前端框架的静态页面，数据全部来自 GET /batch/{batch_id}。

美术在这里看缩略图、勾选、通过 / 打回（可带备注、可顺带重画）。页面每 3 秒刷新一次状态，
所以出图进度、UE 入库进度都能直接看到。
"""

REVIEW_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ArtFlow 审核 · __BATCH_ID__</title>
<style>
  :root {
    --bg: #15171a; --panel: #1d2024; --line: #2c3036; --text: #e7e9ec; --dim: #9aa1aa;
    --accent: #d8a24a; --ok: #5cb87a; --bad: #d9614c; --info: #5a9bd5;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text);
         font: 14px/1.5 "Segoe UI", "Microsoft YaHei UI", system-ui, sans-serif; }
  header { position: sticky; top: 0; z-index: 2; background: rgba(21,23,26,.96);
           border-bottom: 1px solid var(--line); padding: 14px 24px; }
  h1 { margin: 0 0 4px; font-size: 17px; font-weight: 600; letter-spacing: .02em; }
  h1 span { color: var(--dim); font-weight: 400; font-size: 13px; margin-left: 8px; }
  .req { color: var(--dim); max-width: 1100px; white-space: pre-wrap; }
  .bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 10px; }
  .stats { display: flex; flex-wrap: wrap; gap: 6px 14px; color: var(--dim); font-size: 13px; margin-right: auto; }
  .stats b { color: var(--text); font-weight: 600; }
  button { background: var(--panel); color: var(--text); border: 1px solid var(--line);
           border-radius: 6px; padding: 6px 12px; font: inherit; cursor: pointer; }
  button:hover:not(:disabled) { border-color: var(--dim); }
  button:disabled { opacity: .4; cursor: default; }
  button.primary { background: var(--ok); border-color: var(--ok); color: #0c1a10; font-weight: 600; }
  button.danger { border-color: var(--bad); color: var(--bad); }
  input[type=text] { background: var(--panel); color: var(--text); border: 1px solid var(--line);
                     border-radius: 6px; padding: 6px 10px; font: inherit; width: 220px; }
  main { padding: 20px 24px 60px; display: grid; gap: 16px;
         grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); }
  .card { background: var(--panel); border: 1px solid var(--line); border-radius: 10px;
          overflow: hidden; display: flex; flex-direction: column; transition: border-color .15s; }
  .card.sel { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  .thumb { position: relative; aspect-ratio: 1; background: #101214; display: grid; place-items: center;
           color: var(--dim); cursor: pointer; }
  .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .thumb input { position: absolute; top: 10px; left: 10px; width: 20px; height: 20px; accent-color: var(--accent); }
  .badge { position: absolute; top: 10px; right: 10px; font-size: 12px; padding: 2px 8px; border-radius: 99px;
           background: rgba(0,0,0,.65); }
  .b-approved { color: var(--ok); } .b-rejected { color: var(--bad); } .b-imported { color: var(--info); }
  .b-failed { color: var(--bad); } .b-running, .b-queued { color: var(--accent); }
  .meta { padding: 10px 12px 12px; display: grid; gap: 4px; }
  .name { font-weight: 600; } .name small { color: var(--dim); font-weight: 400; margin-left: 6px; }
  .prompt { color: var(--dim); font-size: 12px; display: -webkit-box; -webkit-line-clamp: 3;
            -webkit-box-orient: vertical; overflow: hidden; }
  .note { font-size: 12px; color: var(--bad); }
  .row { display: flex; gap: 6px; margin-top: 4px; }
  .row button { padding: 3px 9px; font-size: 12px; }
  .spin { width: 22px; height: 22px; border: 2px solid var(--line); border-top-color: var(--accent);
          border-radius: 50%; animation: s 1s linear infinite; }
  @keyframes s { to { transform: rotate(360deg); } }
  #toast { position: fixed; bottom: 18px; left: 50%; transform: translateX(-50%); background: var(--panel);
           border: 1px solid var(--line); padding: 8px 16px; border-radius: 8px; opacity: 0; transition: opacity .2s; }
  #toast.on { opacity: 1; }
  dialog { background: var(--bg); border: 1px solid var(--line); padding: 0; max-width: 90vw; }
  dialog img { max-width: 88vw; max-height: 86vh; display: block; }
</style>
</head>
<body>
<header>
  <h1>需求单审核<span id="bid">__BATCH_ID__</span></h1>
  <div class="req" id="req"></div>
  <div class="bar">
    <div class="stats" id="stats"></div>
    <button id="selAll">全选待审</button>
    <input type="text" id="note" placeholder="打回备注（可选）">
    <button class="danger" id="reject" disabled>打回</button>
    <button class="danger" id="redraw" disabled>打回并重画</button>
    <button class="primary" id="approve" disabled>通过所选</button>
  </div>
</header>
<main id="grid"></main>
<div id="toast"></div>
<dialog id="dlg"><img id="big" alt=""></dialog>
<script>
const BATCH = "__BATCH_ID__";
const sel = new Set();
let last = null;

const $ = (id) => document.getElementById(id);
function toast(msg) { const t = $("toast"); t.textContent = msg; t.classList.add("on");
  clearTimeout(toast.h); toast.h = setTimeout(() => t.classList.remove("on"), 2600); }
function esc(s) { return (s ?? "").toString().replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c])); }

function state(it) {
  if (it.imported_at) return ["imported", "已入库"];
  if (it.import_failed) return ["failed", "入库失败"];
  if (it.status === "queued") return ["queued", "排队中"];
  if (it.status === "running") return ["running", "出图中"];
  if (it.status === "failed" || it.status === "cancelled") return ["failed", "出图失败"];
  if (it.review === "approved") return [it.claimed_by ? "running" : "approved", it.claimed_by ? "入库中" : "已通过"];
  if (it.review === "rejected") return ["rejected", "已打回"];
  return ["pending", "待审核"];
}
const selectable = (it) => it.status === "done" && !it.imported_at;

const fmt = (s) => s == null ? "-" : s < 120 ? `${s.toFixed(1)}s` :
  s < 3600 ? `${Math.floor(s / 60)}分${Math.round(s % 60)}秒` : `${Math.floor(s / 3600)}时${Math.round(s % 3600 / 60)}分`;
// 耗时拆分：机器时间（出图 + 入库 + 系统延迟）和人等待（图出完在等审核、机器空闲）分开显示
function timeHtml(b) {
  const t = b.time;
  if (!t) return "";
  const head = t.finished ? "提交→最后一张入库" : "已用时";
  const llm = t.llm_s != null ? ` · 另有 LLM 拆解 ${fmt(t.llm_s)}` : "";
  return `<span class="time" title="人等待 = 有图在等审核、且没有在出图或入库的时间">${head} <b>${fmt(t.elapsed_s)}</b>` +
    ` = 机器 <b>${fmt(t.machine_s)}</b> + 等审核 <b>${fmt(t.review_wait_s)}</b>${llm}</span>`;
}

function render(b) {
  last = b;
  $("req").textContent = b.requirement || "";
  const c = b.counts;
  const total = b.items.length;
  $("stats").innerHTML = `<span>共 <b>${total}</b> 张</span><span>出图中 <b>${c.queued + c.running}</b></span>` +
    `<span>待审 <b>${c.pending_review}</b></span><span>通过 <b>${c.approved}</b></span>` +
    `<span>打回 <b>${c.rejected}</b></span><span>已入库 <b>${c.imported}</b></span>` +
    timeHtml(b);
  for (const id of [...sel]) { const it = b.items.find(x => x.job_id === id); if (!it || !selectable(it)) sel.delete(id); }
  const grid = $("grid");
  grid.innerHTML = b.items.map(it => {
    const [cls, label] = state(it);
    const img = it.thumb_url ? `<img loading="lazy" src="${it.thumb_url}?v=${it.seed}" alt="">`
      : (it.status === "queued" || it.status === "running" ? `<div class="spin"></div>` : `<span>无图</span>`);
    const box = selectable(it) ? `<input type="checkbox" data-id="${it.job_id}" ${sel.has(it.job_id) ? "checked" : ""}>` : "";
    const note = it.review_note && it.review === "rejected" ? `<div class="note">打回：${esc(it.review_note)}</div>` : "";
    const err = it.error && it.status !== "done" ? `<div class="note">${esc(it.error)}</div>` :
      (it.import_error ? `<div class="note">入库：${esc(it.import_error)}</div>` : "");
    const canRetry = ["failed", "cancelled"].includes(it.status) || it.review === "rejected" || it.import_failed;
    return `<div class="card ${sel.has(it.job_id) ? "sel" : ""}" data-id="${it.job_id}">
      <div class="thumb" data-img="${it.image_url || ""}">${img}${box}<span class="badge b-${cls}">${label}</span></div>
      <div class="meta">
        <div class="name">${esc(it.asset)}<small>${esc(it.name_zh)}</small></div>
        <div class="prompt" title="${esc(it.prompt)}">${esc(it.prompt)}</div>${note}${err}
        <div class="row">${canRetry ? `<button data-retry="${it.job_id}">重跑这张</button>` : ""}</div>
      </div></div>`;
  }).join("");
  const n = sel.size;
  $("approve").disabled = $("reject").disabled = $("redraw").disabled = n === 0;
  $("approve").textContent = n ? `通过所选（${n}）` : "通过所选";
}

async function refresh() {
  try {
    const r = await fetch(`/batch/${BATCH}`);
    if (!r.ok) { $("stats").textContent = `读取失败：HTTP ${r.status}`; return; }
    render(await r.json());
  } catch (e) { $("stats").textContent = "orchestrator 不可达"; }
}

async function act(body) {
  const r = await fetch(`/batch/${BATCH}/review`, { method: "POST", headers: {"Content-Type": "application/json"},
                                                    body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) { toast(`失败：${JSON.stringify(j.detail)}`); return; }
  const bad = j.results.filter(x => !x.ok);
  toast(bad.length ? `${j.results.length - bad.length} 张成功，${bad.length} 张跳过：${bad[0].reason}` : `已处理 ${j.results.length} 张`);
  sel.clear(); $("note").value = ""; refresh();
}

$("grid").addEventListener("click", async (e) => {
  const t = e.target;
  if (t.matches("input[type=checkbox]")) { t.checked ? sel.add(t.dataset.id) : sel.delete(t.dataset.id); render(last); return; }
  if (t.dataset.retry) {
    const r = await fetch(`/batch/${BATCH}/items/${t.dataset.retry}/retry`, { method: "POST" });
    const j = await r.json(); toast(r.ok ? "已重新排队" : `失败：${j.detail}`); refresh(); return;
  }
  const th = t.closest(".thumb");
  if (th && th.dataset.img) { $("big").src = th.dataset.img; $("dlg").showModal(); }
});
$("dlg").addEventListener("click", () => $("dlg").close());
$("selAll").onclick = () => { last.items.filter(it => selectable(it) && it.review !== "approved").forEach(it => sel.add(it.job_id)); render(last); };
$("approve").onclick = () => act({ approve: [...sel] });
$("reject").onclick = () => act({ reject: [...sel], note: $("note").value });
$("redraw").onclick = () => act({ reject: [...sel], note: $("note").value, redraw: true });
refresh(); setInterval(refresh, 3000);
</script>
</body>
</html>
"""


def render_review_page(batch_id: str) -> str:
    # batch_id 已在路由里校验过只含 [A-Za-z0-9_]，直接替换不会造成注入
    return REVIEW_HTML.replace("__BATCH_ID__", batch_id)

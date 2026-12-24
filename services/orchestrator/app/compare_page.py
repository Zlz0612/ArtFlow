"""多模型贴图对比页（GET /compare/{compare_id}）：并排显示同一描述、同一 seed 下各底模的结果。

数据来自 GET /compare/{id}/data，每 2 秒刷新，全部结束后停止。
「平铺」把同一张图按 1×1 / 2×2 / 3×3 重复铺开（纯 CSS 背景重复，不是另外生成的图），用来看有没有接缝。
"""

COMPARE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ArtFlow 多模型贴图对比</title>
<style>
  :root { --bg: #15171a; --panel: #1d2024; --line: #2c3036; --text: #e7e9ec; --dim: #9aa1aa;
          --accent: #5a9bd5; --bad: #d9614c; }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text); padding: 24px 28px;
         font: 15px/1.5 "Segoe UI", "Microsoft YaHei UI", system-ui, sans-serif; }
  header { display: flex; flex-wrap: wrap; gap: 12px 24px; align-items: end; margin-bottom: 18px; }
  h1 { margin: 0; font-size: 22px; font-weight: 600; overflow-wrap: anywhere; }
  .sub { color: var(--dim); font-size: 13px; }
  .tiles { margin-left: auto; display: flex; gap: 6px; align-items: center; color: var(--dim); }
  button { background: var(--panel); color: var(--text); border: 1px solid var(--line); border-radius: 6px;
           padding: 6px 14px; font: inherit; cursor: pointer; }
  button[aria-pressed=true] { border-color: var(--accent); color: var(--accent); }
  button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  main { display: grid; gap: 16px; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); }
  article { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
  .img { aspect-ratio: 1; background: #101214 repeat 0 0; display: grid; place-items: center; color: var(--dim); }
  .meta { padding: 12px 14px 14px; }
  .name { font-size: 17px; font-weight: 600; }
  .row { color: var(--dim); font-size: 13px; }
  .row b { color: var(--text); font-weight: 600; }
  .err { color: var(--bad); font-size: 13px; overflow-wrap: anywhere; }
</style>
</head>
<body>
<header>
  <div><h1 id="prompt">读取中…</h1><div class="sub" id="sub"></div></div>
  <div class="tiles">平铺
    <button data-n="1" aria-pressed="true">1×1</button>
    <button data-n="2" aria-pressed="false">2×2</button>
    <button data-n="3" aria-pressed="false">3×3</button>
  </div>
</header>
<main id="grid"></main>
<script>
const ID = "__COMPARE_ID__";
const STATE = { queued: "排队中", running: "生成中", failed: "失败", cancelled: "已取消" };
let tile = 1, timer = null;
const $ = (id) => document.getElementById(id);
const el = (cls, text) => { const d = document.createElement("div"); d.className = cls; d.textContent = text || ""; return d; };

function applyTile() {
  document.querySelectorAll(".img").forEach(d => { d.style.backgroundSize = `${100 / tile}% ${100 / tile}%`; });
  document.querySelectorAll("button[data-n]").forEach(b => b.setAttribute("aria-pressed", String(+b.dataset.n === tile)));
}
function card(it) {
  const a = document.createElement("article");
  const img = el("img", it.image_url ? "" : STATE[it.status] || it.status);
  if (it.image_url) img.style.backgroundImage = `url("${it.image_url}")`;
  const meta = el("meta");
  meta.append(el("name", it.label));
  const row = el("row", "生成 ");
  const b = document.createElement("b");
  b.textContent = it.generate_s == null ? "-" : `${it.generate_s.toFixed(1)} s`;
  row.append(b, it.seam_score ? `　接缝分 ${it.seam_score}（≈1 无缝）` : "");
  meta.append(row, el("row", it.sampling || ""));
  if (it.style_prompt) meta.append(el("row", `风格词：${it.style_prompt}`));
  if (it.error) meta.append(el("err", it.error));
  a.append(img, meta);
  return a;
}
async function refresh() {
  try {
    const r = await fetch(`/compare/${ID}/data`);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const d = await r.json();
    $("prompt").textContent = d.prompt;
    $("sub").textContent = `同一描述 · 同一 seed ${d.seed} · 每个模型用各自的推荐参数`;
    $("grid").replaceChildren(...d.items.map(card));
    applyTile();
    if (d.items.every(i => !["queued", "running"].includes(i.status))) clearInterval(timer);
  } catch (e) { $("sub").textContent = `读取失败：${e.message}`; }
}
document.querySelectorAll("button[data-n]").forEach(b => b.onclick = () => { tile = +b.dataset.n; applyTile(); });
timer = setInterval(refresh, 2000);
refresh();
</script>
</body>
</html>
"""


def render_compare_page(compare_id: str) -> str:
    # compare_id 已在路由里校验过只含 [A-Za-z0-9_]
    return COMPARE_HTML.replace("__COMPARE_ID__", compare_id)

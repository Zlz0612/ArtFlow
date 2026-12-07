"""报告输出：CSV + 自包含 HTML（可按严重度 / 类别 / 关键字筛选）。只用标准库，不依赖 unreal。

输入是 ScanResult.to_dict() 的结果（普通 dict），方便在编辑器外测试，也方便把 JSON 存档后重新出报告。
"""

from __future__ import annotations

import csv
import html
import json
from pathlib import Path

CSV_FIELDS = ["severity", "rule_id", "category", "title", "asset", "asset_class", "message", "fixable", "fix_mode"]
_SEV_ORDER = {"error": 0, "warning": 1, "info": 2}


def _titles(result: dict) -> dict:
    return {r["id"]: r["title"] for r in result.get("rules", [])}


def sorted_issues(result: dict) -> list[dict]:
    return sorted(result.get("issues", []), key=lambda i: (_SEV_ORDER.get(i["severity"], 9), i["rule_id"], i["asset"]))


def write_csv(result: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    titles = _titles(result)
    # utf-8-sig：Excel 直接双击打开不乱码
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for i in sorted_issues(result):
            w.writerow({**{k: i.get(k, "") for k in CSV_FIELDS}, "title": titles.get(i["rule_id"], ""),
                        "fixable": "yes" if i.get("fix_mode") else "no", "fix_mode": i.get("fix_mode") or ""})
    return path


def write_json(result: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


_CSS = """
body{font:14px/1.5 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:24px;color:#1d1d1f;background:#fafafa}
h1{font-size:20px;margin:0 0 4px} .meta{color:#666;font-size:12px;margin-bottom:16px}
.cards{display:flex;gap:12px;margin:12px 0 16px}
.card{background:#fff;border:1px solid #e3e3e3;border-radius:6px;padding:10px 16px;min-width:110px}
.card b{display:block;font-size:22px} .card.error b{color:#c62828} .card.warning b{color:#b26a00} .card.info b{color:#1565c0}
.filters{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px}
.filters input[type=search]{padding:4px 8px;min-width:260px}
table{border-collapse:collapse;width:100%;background:#fff;font-size:13px}
th,td{border-bottom:1px solid #eee;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f3f3f3;position:sticky;top:0;cursor:pointer}
.sev{font-weight:600;text-transform:uppercase;font-size:11px}
.sev.error{color:#c62828}.sev.warning{color:#b26a00}.sev.info{color:#1565c0}
code{font-size:12px;color:#444;word-break:break-all} .fix{font-size:11px;color:#2e7d32}.fix.irr{color:#b26a00}
details{margin-top:24px} pre{white-space:pre-wrap;font-size:11px;background:#fff;border:1px solid #eee;padding:8px}
"""

_JS = """
const rows=[...document.querySelectorAll('tbody tr')];
function apply(){
  const sev=[...document.querySelectorAll('input[name=sev]:checked')].map(e=>e.value);
  const cat=document.getElementById('cat').value, q=document.getElementById('q').value.toLowerCase();
  let n=0;
  rows.forEach(r=>{const ok=sev.includes(r.dataset.sev)&&(!cat||r.dataset.cat===cat)&&(!q||r.textContent.toLowerCase().includes(q));
    r.style.display=ok?'':'none'; if(ok)n++;});
  document.getElementById('shown').textContent=n;
}
document.querySelectorAll('input,select').forEach(e=>e.addEventListener('input',apply));
document.querySelectorAll('th').forEach((th,idx)=>th.addEventListener('click',()=>{
  const tb=th.closest('table').tBodies[0], asc=th.dataset.asc!=='1'; th.dataset.asc=asc?'1':'0';
  [...tb.rows].sort((a,b)=>(a.cells[idx].dataset.k||a.cells[idx].textContent).localeCompare(b.cells[idx].dataset.k||b.cells[idx].textContent)*(asc?1:-1)).forEach(r=>tb.appendChild(r));
}));
apply();
"""


def render_html(result: dict, title: str = "ArtFlow 资产规范检查报告") -> str:
    e = html.escape
    titles = _titles(result)
    counts = result.get("counts", {})
    issues = sorted_issues(result)
    cats = sorted({i["category"] for i in issues})
    rows = []
    for i in issues:
        fix = ""
        if i.get("fix_mode") == "undoable":
            fix = '<span class="fix">可修复 · 可撤销</span>'
        elif i.get("fix_mode") == "irreversible":
            fix = '<span class="fix irr">可修复 · 不可撤销</span>'
        rows.append(
            f'<tr data-sev="{e(i["severity"])}" data-cat="{e(i["category"])}">'
            f'<td data-k="{_SEV_ORDER.get(i["severity"], 9)}"><span class="sev {e(i["severity"])}">{e(i["severity"])}</span></td>'
            f'<td>{e(i["rule_id"])}<br><small>{e(titles.get(i["rule_id"], ""))}</small></td>'
            f'<td><code>{e(i["asset"])}</code><br><small>{e(i.get("asset_class", ""))}</small></td>'
            f'<td>{e(i["message"])}</td><td>{fix}</td></tr>')
    rule_errors = result.get("rule_errors") or []
    err_block = ""
    if rule_errors:
        err_block = "<details open><summary>规则执行异常（规则本身的 bug，不是资产问题）：" \
                    f"{len(rule_errors)} 条</summary>" + "".join(
                        f"<pre>{e(x['rule_id'])} @ {e(x['asset'])}\n{e(x['error'])}</pre>" for x in rule_errors) + "</details>"
    cat_opts = "".join(f'<option value="{e(c)}">{e(c)}</option>' for c in cats)
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{e(title)}</title><style>{_CSS}</style></head><body>
<h1>{e(title)}</h1>
<div class="meta">扫描路径：{e(', '.join(result.get('roots', [])))} · 时间：{e(result.get('started_at', ''))}
 · 耗时 {result.get('duration_s', 0)} s · 资产 {result.get('asset_count', 0)} 个 · 目录 {result.get('folder_count', 0)} 个
 {'· <b>扫描被取消，结果不完整</b>' if result.get('cancelled') else ''}<br>配置：{e(' + '.join(result.get('config_sources', [])))}</div>
<div class="cards">
 <div class="card error"><b>{counts.get('error', 0)}</b>Error</div>
 <div class="card warning"><b>{counts.get('warning', 0)}</b>Warning</div>
 <div class="card info"><b>{counts.get('info', 0)}</b>Info</div>
 <div class="card"><b>{sum(1 for i in issues if i.get('fix_mode'))}</b>可自动修复</div>
</div>
<div class="filters">
 <label><input type="checkbox" name="sev" value="error" checked> Error</label>
 <label><input type="checkbox" name="sev" value="warning" checked> Warning</label>
 <label><input type="checkbox" name="sev" value="info" checked> Info</label>
 <select id="cat"><option value="">全部类别</option>{cat_opts}</select>
 <input id="q" type="search" placeholder="搜索资产 / 规则 / 描述">
 <span>显示 <b id="shown">0</b> / {len(issues)}</span>
</div>
<table><thead><tr><th>严重度</th><th>规则</th><th>资产</th><th>问题</th><th>修复</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
{err_block}
<script>{_JS}</script></body></html>"""


def write_html(result: dict, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(result), encoding="utf-8")
    return path


def write_all(result: dict, out_dir: str | Path, stem: str) -> dict:
    out_dir = Path(out_dir)
    return {
        "html": str(write_html(result, out_dir / f"{stem}.html")),
        "csv": str(write_csv(result, out_dir / f"{stem}.csv")),
        "json": str(write_json(result, out_dir / f"{stem}.json")),
    }

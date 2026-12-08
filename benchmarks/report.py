"""P7 指标页生成器：benchmarks/results/p7/<run_id>/ + 人工基线 → docs/metrics.md + docs/img/metrics_*.png。

执行环境：容器内（orchestrator 镜像里有 matplotlib、PyYAML 和中文字体），由 Run-ArtFlow.ps1 -Mode Report 调用：
    python /repo/benchmarks/report.py --repo /repo [--run-id p7_20261208_office]
不指定 --run-id 时取最新的一轮正式基准（名字里带 smoke 的冒烟轮次不算）。

输入（全部是仓库里的文件，报告可以在任何机器上复现）：
    benchmarks/props_20.yaml                     档位、基线估计值
    benchmarks/results/p7/<run>/results.json     服务端每步耗时、重试、质量（app.bench run / export 写）
    benchmarks/results/p7/<run>/ue_import.json   UE 导入、LOD、碰撞、P1 检查（artflow.bench 写）
    benchmarks/results/p7/<run>/manual_fix.csv   作者填的人工修整时间
    benchmarks/baseline/timesheet.csv            作者手做道具的计时（没有就用估计值，并在页面上标明）

数字的口径见生成页面里的「测量方法」一节；改口径时同时改那一节，两者不能脱节。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

TIERS = ["simple", "medium", "complex"]
TIER_ZH = {"simple": "简单", "medium": "中等", "complex": "复杂"}
COLD_LOAD_S = 60.0          # meshgen 模型加载超过它视为冷启动（磁盘缓存是冷的）

# 分步堆叠图的分组（顺序即图例顺序，颜色按 dataviz 参考调色板 1–5 号槽位，已跑校验脚本）
GROUPS = [
    ("concept", "概念图出图", "#257de0"),
    ("load", "出模：模型加载", "#f47230"),
    ("mesh", "出模：抠图 / 生成 / 后处理", "#00b894"),
    ("blender", "Blender 无头处理", "#f2a600"),
    ("other", "其余（下载 / 打包 / UE 导入）", "#ee7fac"),
]


# ------------------------------------------------------------------ 读取
def latest_run(results_dir: Path, full_n: int = 20) -> str:
    """默认取最新一轮「完整」基准（道具数 >= full_n）；没有完整的才退回最新一轮。
    名字带 smoke / demo 的轮次永远不选：冒烟和录屏用的单道具轮次不能顶替正式结果。"""
    runs = []
    for d in results_dir.iterdir():
        f = d / "results.json"
        if d.is_dir() and not any(x in d.name for x in ("smoke", "demo")) and f.is_file():
            r = json.loads(f.read_text("utf-8"))
            runs.append((len(r.get("props") or []) >= full_n, r.get("started_at", ""), d.name))
    if not runs:
        raise SystemExit(f"{results_dir} 下没有正式基准结果（先 -Mode Bench）")
    return max(runs)[2]


def read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    return list(csv.DictReader(io.StringIO(path.read_text("utf-8-sig"))))


def to_float(v: Any) -> float | None:
    try:
        return float(str(v).strip()) if str(v).strip() != "" else None
    except ValueError:
        return None


def parse_hhmm(s: str) -> datetime | None:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%H:%M", "%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def baseline_minutes(rows: list[dict[str, str]]) -> dict[str, dict[str, Any]]:
    """timesheet.csv → {prop_id: {minutes, steps{step: min}}}。minutes 列优先；没填就用 start / end 算。
    同一工序可以有多行（中途休息时分段记）。一行都没填时间的道具不算「已测」。"""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        pid = (r.get("prop_id") or "").strip()
        m = to_float(r.get("minutes"))
        if m is None:
            a, b = parse_hhmm(r.get("start", "")), parse_hhmm(r.get("end", ""))
            if a and b:
                m = (b - a).total_seconds() / 60
                if m < 0:      # 跨午夜
                    m += 24 * 60
        if not pid or m is None:
            continue
        e = out.setdefault(pid, {"minutes": 0.0, "steps": {}, "asset": r.get("asset", "")})
        e["minutes"] += m
        step = (r.get("step") or "99_other").strip()
        e["steps"][step] = e["steps"].get(step, 0.0) + m
    return out


def meshgen_load_s(note: str) -> float:
    m = re.search(r"load=([\d.]+)s", note or "")
    return float(m.group(1)) if m else 0.0


# ------------------------------------------------------------------ 计算（纯函数，单元测试覆盖）
def prop_rows(results: dict[str, Any], ue: dict[str, Any] | None, manual: list[dict[str, str]]) -> list[dict[str, Any]]:
    ue_by = {r["id"]: r for r in (ue or {}).get("results", [])}
    mf_by = {r.get("prop_id"): r for r in manual}
    rows = []
    for i, p in enumerate(results["props"]):
        groups = dict.fromkeys([g[0] for g in GROUPS], 0.0)
        load_total, load_max = 0.0, 0.0
        for a in p["attempts"]:
            load = meshgen_load_s(a.get("meshgen_note", ""))
            load_total += load
            load_max = max(load_max, load)
            for k, v in (a.get("concept_steps") or {}).items():
                if k == "queue_wait":
                    continue
                groups["concept" if k == "comfyui_generate" else "other"] += v
            for k, v in (a.get("mesh_steps") or {}).items():
                if k == "queue_wait":
                    continue
                if k == "meshgen_generate":
                    groups["load"] += min(load, v)
                    groups["mesh"] += max(v - load, 0.0)
                elif k == "blender_process":
                    groups["blender"] += v
                else:
                    groups["other"] += v
        u = ue_by.get(p["id"]) or {}
        ue_s = sum((u.get("steps_s") or {}).values()) if u.get("ok") else 0.0
        groups["other"] += ue_s
        mf = mf_by.get(p["id"]) or {}
        manual_min = to_float(mf.get("manual_fix_min"))
        usable = (mf.get("usable") or "").strip().lower()
        machine_s = sum(groups.values())
        rows.append({
            "id": p["id"], "tier": p["tier"], "asset": p["asset"], "anchor": p.get("anchor"),
            "ok": bool(p["ok"]), "first_pass": bool(p.get("first_pass")), "retries": int(p.get("retries", 0)),
            "groups_s": {k: round(v, 2) for k, v in groups.items()},
            "server_s": round(machine_s - ue_s, 1), "ue_s": round(ue_s, 2), "machine_s": round(machine_s, 1),
            # 冷启动看单次加载：多次重试的加载时间加起来超过阈值不算冷启动
            "cold": load_max > COLD_LOAD_S, "load_s": round(load_max, 1),
            "iou": (p.get("quality") or {}).get("iou"), "lod_tris": u.get("lod_tris") or (p.get("quality") or {}).get("lod_tris"),
            "collision": u.get("collision"), "size_cm": u.get("size_cm"),
            "p1": u.get("validation_counts"), "ue_ok": bool(u.get("ok")),
            "manual_fix_min": manual_min, "usable": usable if usable in ("y", "n") else "",
            "fixed_what": (mf.get("fixed_what") or "").strip(),
            "order": i,
        })
    return rows


def _mean(xs: list[float]) -> float | None:
    return round(statistics.mean(xs), 2) if xs else None


def _median(xs: list[float]) -> float | None:
    return round(statistics.median(xs), 2) if xs else None


def tier_summary(rows: list[dict[str, Any]], baseline: dict[str, dict[str, Any]], props_tier: dict[str, str],
                 estimate: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """每档（加 all）汇总。管线单资产耗时 = 机器时间 + 人工修整；人工修整没填齐时 total 标 incomplete。
    机器时间的均值 / 中位数都排除冷启动的那个道具（另行单列），否则一次性的磁盘冷读会被平摊进每个道具。"""
    out = {}
    for tier in TIERS + ["all"]:
        rs = [r for r in rows if tier == "all" or r["tier"] == tier]
        if not rs:
            continue
        warm = [r for r in rs if r["ok"] and not r["cold"]]
        machine_min = [r["machine_s"] / 60 for r in warm]
        fixes = [r["manual_fix_min"] for r in rs if r["ok"] and r["manual_fix_min"] is not None]
        okc = [r for r in rs if r["ok"]]
        measured = [b["minutes"] for pid, b in baseline.items() if tier == "all" or props_tier.get(pid) == tier]
        est = (estimate.get("minutes") or {})
        est_val = _mean([float(v) for v in est.values()]) if tier == "all" else est.get(tier)
        base = _mean(measured) if measured else (float(est_val) if est_val is not None else None)
        machine_mean = _mean(machine_min)
        fix_mean = _mean(fixes)
        complete = bool(okc) and len(fixes) == len(okc)
        total = round(machine_mean + (fix_mean or 0.0), 2) if machine_mean is not None else None
        saving = round(1 - total / base, 4) if (total is not None and base) else None
        out[tier] = {
            "n": len(rs), "ok": len(okc), "first_pass": sum(r["first_pass"] for r in rs),
            "retries": sum(r["retries"] for r in rs), "usable_n": sum(r["usable"] == "y" for r in rs),
            "unusable_n": sum(r["usable"] == "n" for r in rs),
            "machine_mean_min": machine_mean, "machine_median_min": _median(machine_min),
            "machine_max_min": round(max(machine_min), 2) if machine_min else None,
            "fix_mean_min": fix_mean, "fix_n": len(fixes), "total_mean_min": total, "total_complete": complete,
            "baseline_min": base, "baseline_measured": bool(measured), "baseline_n": len(measured),
            "saving": saving,
        }
    return out


# ------------------------------------------------------------------ 画图
def setup_mpl():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    for name in ("WenQuanYi Micro Hei", "Microsoft YaHei", "Noto Sans CJK SC", "SimHei"):
        if any(f.name == name for f in font_manager.fontManager.ttflist):
            plt.rcParams["font.sans-serif"] = [name, "DejaVu Sans"]
            break
    plt.rcParams.update({"axes.unicode_minus": False, "axes.spines.top": False, "axes.spines.right": False,
                         "axes.spines.left": False, "axes.edgecolor": "#cccccc", "axes.labelcolor": "#666666",
                         "xtick.color": "#666666", "ytick.color": "#191919", "font.size": 10,
                         "axes.grid": True, "axes.grid.axis": "x", "grid.color": "#eeeeee", "grid.linewidth": 0.8,
                         "axes.axisbelow": True, "figure.dpi": 110, "savefig.bbox": "tight"})
    return plt


def chart_steps(rows: list[dict[str, Any]], path: Path) -> None:
    """每个道具一根横条，按步骤分组堆叠（秒）。档位之间留空行分隔。"""
    plt = setup_mpl()
    order = []
    for t in TIERS:
        tier_rows = [r for r in rows if r["tier"] == t]
        if tier_rows:
            if order:
                order.append(None)
            order += tier_rows
    labels = ["" if r is None else f"{r['id']} {r['asset']}" + ("（冷启动）" if r["cold"] else "")
              + ("" if r["ok"] else "（失败）") for r in order]
    fig, ax = plt.subplots(figsize=(9, 0.32 * len(order) + 1.6))
    y = list(range(len(order)))[::-1]
    left = [0.0] * len(order)
    for key, name, color in GROUPS:
        vals = [0.0 if r is None else r["groups_s"][key] for r in order]
        ax.barh(y, vals, left=left, height=0.62, color=color, edgecolor="white", linewidth=1.2, label=name)
        left = [a + b for a, b in zip(left, vals)]
    for yi, r, total in zip(y, order, left):
        if r is not None:
            note = f"{total:.0f}s" + (f"  重试 {r['retries']}" if r["retries"] else "")
            ax.text(total + max(left) * 0.01, yi, note, va="center", fontsize=8.5, color="#666666")
    ax.set_yticks(y, labels)
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel("秒（含失败重试的耗时）")
    ax.set_xlim(0, max(left) * 1.15)
    ax.legend(loc="lower center", bbox_to_anchor=(0.45, 1.0), ncol=3, frameon=False, fontsize=8.5)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)


def chart_vs_baseline(summary: dict[str, dict[str, Any]], path: Path) -> None:
    """每档两根横条：管线单资产耗时 vs 人工基线（分钟）。估计的基线用斜线纹理 + 文字标注，不只靠颜色区分。"""
    plt = setup_mpl()
    tiers = [t for t in TIERS if t in summary]
    fig, ax = plt.subplots(figsize=(9, 0.95 * len(tiers) + 1.4))
    h = 0.34
    ymax = 0.0
    for i, t in enumerate(tiers):
        s = summary[t]
        y0 = len(tiers) - 1 - i
        pipe = s["total_mean_min"] or 0.0
        base = s["baseline_min"] or 0.0
        ymax = max(ymax, pipe, base)
        ax.barh(y0 + h / 2, pipe, height=h, color=GROUPS[0][2], edgecolor="white", linewidth=1.2,
                label="管线（机器时间 + 人工修整）" if i == 0 else None)
        ax.barh(y0 - h / 2, base, height=h, color="#c9c9c9", edgecolor="#8a8a8a", linewidth=0.8,
                hatch=None if s["baseline_measured"] else "///", label=None)
        pipe_note = f"{pipe:.1f} 分钟" + ("" if s["total_complete"] else "（人工修整未填齐）")
        base_note = f"{base:.0f} 分钟" + (f"（实测 {s['baseline_n']} 个）" if s["baseline_measured"] else "（估计值）")
        ax.text(pipe + 2, y0 + h / 2, pipe_note, va="center", fontsize=9, color="#191919")
        ax.text(base + 2, y0 - h / 2, base_note, va="center", fontsize=9, color="#191919")
    from matplotlib.patches import Patch

    handles = [Patch(color=GROUPS[0][2], label="管线（机器时间 + 人工修整）")]
    if any(summary[t]["baseline_measured"] for t in tiers):
        handles.append(Patch(facecolor="#c9c9c9", edgecolor="#8a8a8a", label="人工基线（实测）"))
    if not all(summary[t]["baseline_measured"] for t in tiers):
        handles.append(Patch(facecolor="#c9c9c9", edgecolor="#8a8a8a", hatch="///", label="人工基线（估计值）"))
    ax.legend(handles=handles, loc="lower center", bbox_to_anchor=(0.45, 1.0), ncol=3, frameon=False, fontsize=9)
    ax.set_yticks(range(len(tiers)), [TIER_ZH[t] for t in tiers][::-1])
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel("单个道具从概念到引擎可用（分钟）")
    ax.set_xlim(0, ymax * 1.3 + 5)
    fig.savefig(path)
    plt.close(fig)


# ------------------------------------------------------------------ Markdown
def fmt(v: Any, nd: int = 1, suffix: str = "") -> str:
    if v is None or v == "":
        return "—"
    if isinstance(v, float):
        return f"{v:.{nd}f}{suffix}"
    return f"{v}{suffix}"


def pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.0f}%"


OTHER_MODULES = """| 模块 | 实测内容 | 数字 | 出处 |
|---|---|---|---|
| P1 规范检查 | 扫描 79 个资产 / 13 个目录 | 0.06 s；测试资产预置问题全部检出，修复后复检 0 Error | [validation.md](validation.md) |
| P2 概念图 / 贴图 | UE 面板点一次 → Content Browser 出结果 | 概念图 104 s、无缝贴图 135 s（经 MCP 调用，含 UE 导入） | [agent.md](agent.md) 第 4 节 |
| P3 图生 3D | 三类验收道具，概念图 → 引擎可用 | 84–100 s，P1 检查 0 问题 | [mesh_pipeline.md](mesh_pipeline.md) |
| P4 特效 Flipbook | 一句描述 → 场景里播放的序列帧粒子 | 93 s（16 帧 512px），出帧占 94–97% | [vfx_flipbook.md](vfx_flipbook.md) |
| P5 Agent | 经 Unreal MCP 开放的编辑器工具 | 47 个；10 条演示指令全部通过，批量改 16 个 MI 0.2 s | [agent_prompts.md](agent_prompts.md) |
| P6 Dify 工作流 | 需求单 → 6 张概念图入库（扣掉人等待） | 机器时间约 602 s（LLM 7.9 s + 出图 580.5 s + 入库 13.6 s） | [dify_workflow.md](dify_workflow.md) |
"""


def find_cold(results_dir: Path) -> tuple[str, str, float] | None:
    """在所有轮次（含冒烟）里找单次 meshgen 加载最长、超过阈值的那次。"""
    best = None
    for f in sorted(results_dir.glob("*/results.json")):
        for p in json.loads(f.read_text("utf-8")).get("props") or []:
            for a in p.get("attempts") or []:
                load = meshgen_load_s(a.get("meshgen_note", ""))
                if load > COLD_LOAD_S and (best is None or load > best[2]):
                    best = (f.parent.name, f"{p['id']} {p['asset']}", load)
    return best


def render_md(run: dict[str, Any], rows: list[dict[str, Any]], summary: dict[str, dict[str, Any]],
              baseline: dict[str, dict[str, Any]], estimate: dict[str, Any], run_dir_rel: str,
              other_cold: tuple[str, str, float] | None = None) -> str:
    gpu = run.get("gpu") or {}
    any_est = any(not s["baseline_measured"] for t, s in summary.items() if t != "all")
    no_measured = not baseline
    fix_missing = sum(1 for r in rows if r["ok"] and r["manual_fix_min"] is None)
    cold = [r for r in rows if r["cold"]]
    L: list[str] = []
    L.append("# ArtFlow 指标页（P7 基准）")
    L.append("")
    L.append(f"> 由 `benchmarks/report.py` 生成于 {datetime.now():%Y-%m-%d %H:%M}，数据：`{run_dir_rel}/`。不要手改本页，改数据后重新运行 `-Mode Report`。")
    L.append("")
    if no_measured:
        L.append(f"> ⚠️ **基线为估计值。** 作者还没有亲手做道具计时，下面所有「节省比例」都是和估计值（{estimate.get('source', '未注明来源')}）比出来的，**不能当作实测结论引用**。")
        L.append("")
    elif any_est:
        L.append("> ⚠️ **部分档位的基线为估计值**（表中标「估计」的行）；只有标「实测」的档位可以引用节省比例。")
        L.append("")
    if fix_missing:
        L.append(f"> ⚠️ 还有 {fix_missing} 个道具没填人工修整时间（`manual_fix.csv`）：这些道具的「管线合计」只含机器时间，偏乐观。")
        L.append("")

    a = summary["all"]
    L.append("## 一句话结论")
    L.append("")
    base_word = "估计的人工基线" if (no_measured or any_est) else "实测人工基线"
    L.append(f"在 {run.get('machine')}（{gpu.get('name')}，{round((gpu.get('vram_mb') or 0) / 1024)} GB，{run.get('profile')} 档）上，"
             f"{a['n']} 个道具中 {a['ok']} 个跑通完整管线，{a['first_pass']} 个一次通过，共重试 {a['retries']} 次；"
             f"热启动时单个道具的机器时间中位数 **{fmt(a['machine_median_min'], 1)} 分钟**（均值 {fmt(a['machine_mean_min'], 1)}，最长 {fmt(a['machine_max_min'], 1)}）"
             + (f"，加上人工修整均值 {fmt(a['fix_mean_min'], 1)} 分钟后为 **{fmt(a['total_mean_min'], 1)} 分钟**" if a["fix_n"] else "")
             + f"；对比{base_word} {fmt(a['baseline_min'], 0)} 分钟"
             + (f"，节省 {pct(a['saving'])}" if a["saving"] is not None else "")
             + ("（人工修整未填齐，结论偏乐观）" if not a["total_complete"] else "") + "。")
    L.append("")

    L.append("## 1. 按档位汇总")
    L.append("")
    L.append("![管线 vs 人工基线](img/metrics_vs_baseline.png)")
    L.append("")
    L.append("| 档位 | 道具数 | 跑通 | 一次通过 | 重试次数 | 机器时间 中位 / 均值（分钟） | 人工修整均值（已填 / 应填） | 管线合计（分钟） | 人工基线（分钟） | 节省 | 可直接用 / 需重做 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for t in TIERS + ["all"]:
        if t not in summary:
            continue
        s = summary[t]
        name = "**全部**" if t == "all" else TIER_ZH[t]
        btag = f"实测 {s['baseline_n']} 个" if s["baseline_measured"] else "**估计**"
        L.append(f"| {name} | {s['n']} | {s['ok']} | {s['first_pass']} | {s['retries']} | "
                 f"{fmt(s['machine_median_min'], 2)} / {fmt(s['machine_mean_min'], 2)} | "
                 f"{fmt(s['fix_mean_min'], 1)}（{s['fix_n']} / {s['ok']}） | "
                 f"{fmt(s['total_mean_min'], 1)}{'' if s['total_complete'] else '＊'} | {fmt(s['baseline_min'], 0)}（{btag}） | "
                 f"{pct(s['saving'])} | {s['usable_n']} / {s['unusable_n']} |")
    L.append("")
    L.append("＊ 人工修整没填齐，合计只是下限。" if not a["total_complete"] else "")
    L.append("机器时间的均值 / 中位数只算跑通的道具，" + ("不含冷启动的道具（见第 2 节）。" if cold else "本轮没有冷启动（见第 2 节）。")
             + "失败道具的耗时在第 2 节单列。")
    L.append("")

    L.append("## 2. 每个道具的分步耗时")
    L.append("")
    L.append("![每个道具的分步耗时](img/metrics_steps.png)")
    L.append("")
    if cold:
        c = cold[0]
        L.append(f"**冷启动**：{', '.join(r['id'] + ' ' + r['asset'] for r in cold)} 的 meshgen 模型加载用了 {fmt(c['load_s'], 0)} s，"
                 f"热启动时是 20–30 s。原因是服务闲置很久后，模型权重已经不在 WSL2 的磁盘缓存里，要从 Docker 卷冷读。"
                 "这是每天第一个任务的真实成本，所以单独列出，没有平摊进均值。")
        L.append("")
    elif other_cold:
        rid, pid, load = other_cold
        L.append(f"**冷启动**：本轮开始前服务已经被冒烟测试预热过，没有冷启动。冷启动在 `{rid}` 里测到过：{pid} 的 meshgen 模型加载用了 "
                 f"{load:.0f} s（热启动 20–30 s），原因是服务闲置约 10 小时后模型权重不在 WSL2 磁盘缓存里。"
                 "每天第一个出模任务要多付这一次的成本，本轮的均值里没有包含它。")
        L.append("")
    L.append("| 道具 | 档位 | 结果 | 重试 | 概念图 s | 模型加载 s | 出模 s | Blender s | 其余 s | UE 导入 s | 机器合计 s | IoU | LOD 面数 | 碰撞凸包 | P1（E / W） | 人工修整 min | 可直接用 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in sorted(rows, key=lambda r: (TIERS.index(r["tier"]), r["id"])):
        g = r["groups_s"]
        p1 = f"{r['p1'].get('error', 0)} / {r['p1'].get('warning', 0)}" if r["p1"] else "—"
        coll = (r["collision"] or {}).get("convex") if r["collision"] else None
        res = ("✅" if r["ok"] else "❌") + ("（冷）" if r["cold"] else "") + ("（锚点）" if r["anchor"] else "")
        L.append(f"| {r['id']} {r['asset']} | {TIER_ZH[r['tier']]} | {res} | {r['retries']} | {fmt(g['concept'])} | "
                 f"{fmt(g['load'])} | {fmt(g['mesh'])} | {fmt(g['blender'])} | {fmt(g['other'] - r['ue_s'])} | "
                 f"{fmt(r['ue_s'], 2) if r['ue_ok'] else '—'} | {fmt(r['machine_s'])} | {fmt(r['iou'], 2)} | "
                 f"{'/'.join(str(x) for x in r['lod_tris']) if r['lod_tris'] else '—'} | {fmt(coll)} | {p1} | "
                 f"{fmt(r['manual_fix_min'], 0)} | {r['usable'] or '—'} |")
    L.append("")
    retried = [p for p in run["props"] if any(not a.get("ok") for a in p["attempts"])]
    fixes = [r for r in rows if r["fixed_what"]]
    if retried or fixes:
        L.append("**重试、失败与人工修整记录**")
        L.append("")
        for p in retried:
            why = " → ".join(f"seed {a.get('seed')}：{a.get('reason') or '通过'}" for a in p["attempts"])
            verdict = "最终通过" if p["ok"] else "重试 %d 次后仍未通过" % p["retries"]
            L.append(f"- {p['id']} {p['asset']}：{verdict}。{why}")
        for r in fixes:
            L.append(f"- {r['id']} {r['asset']}：修整 {fmt(r['manual_fix_min'], 0)} 分钟，{r['fixed_what']}")
        L.append("")

    sup = run.get("superseded") or []
    rec = [p for p in run["props"] if p.get("reconstructed")]
    if sup or rec:
        L.append("**本轮数据的更正记录**（原始数据都在 results.json 里，没有删）")
        L.append("")
        for x in sup:
            L.append(f"- {x['id']} {x['asset']}：第一次结果作废并重跑（{x.get('reason', '')}）。作废的那次机器时间 {fmt(x.get('server_s'))} s，"
                     f"保存在 `superseded` 里，不计入上表。")
        for x in rec:
            L.append(f"- {x['id']} {x['asset']}：{x['reconstructed']}。")
        L.append("")

    L.append("## 3. 人工基线")
    L.append("")
    if baseline:
        L.append("| 道具 | 总耗时（分钟） | 分工序（分钟） |")
        L.append("|---|---|---|")
        for pid, b in sorted(baseline.items()):
            steps = "，".join(f"{k} {v:.0f}" for k, v in sorted(b["steps"].items()))
            L.append(f"| {pid} {b.get('asset', '')} | {b['minutes']:.0f} | {steps} |")
        L.append("")
        L.append("数据来自 `benchmarks/baseline/timesheet.csv`，计时方法见 [baseline_howto.md](baseline_howto.md)。")
    else:
        est_txt = "、".join(f"{TIER_ZH.get(k, k)} {v} 分钟" for k, v in (estimate.get("minutes") or {}).items())
        L.append(f"**还没有实测基线。** 目前用的估计值：{est_txt}（来源：{estimate.get('source')}）。"
                 "作者按 [baseline_howto.md](baseline_howto.md) 亲手做 2–3 个道具并计时后，重新运行 `-Mode Report`，本页会自动改用实测值并去掉警告。")
    L.append("")

    L.append("## 4. 测量方法")
    L.append("")
    L.append(f"- **样本**：`benchmarks/props_20.yaml`，{a['n']} 个道具，按几何难度分三档（简单：单体凸形 2500 面；中等：有凹陷或附件 5000 面，最长边 ≤ 60 cm 的小件 3000 面；复杂：开孔或细长部件，5000–8000 面，CoACD 凸分解碰撞 ≤ 8 块）。参数都落在 P1 规范的预算内。其中 3 个是 P3 验收用过的锚点，用来交叉核对。")
    L.append(f"- **环境**：{run.get('machine')}，{gpu.get('name')} {gpu.get('vram_mb')} MB，{run.get('profile')} 档（SDXL 1024²，Hunyuan3D-2mini-turbo 只用形体模型，module offload），orchestrator {run.get('orchestrator')}。测试时 UE 5.8 编辑器开着，和真实使用一致。")
    L.append("- **顺序**：一个道具做完（概念图 → 出模 → Blender → 贴图打包）再做下一个，模拟「一个美术从概念到引擎做一个道具」。没有先批量出 20 张概念图再批量出模：那样换模型次数少、数字更好看，但不是单资产耗时。")
    L.append(f"- **重试**：任务失败，或概念图投影 IoU < {run.get('retry', {}).get('min_iou')}（模型和概念图对不上），就换 seed 把概念图和模型一起重出，最多 {run.get('retry', {}).get('max_retries')} 次。**失败尝试的耗时也计入机器时间。**")
    L.append("- **机器时间**：服务端每一步的耗时（orchestrator 的 SQLite 记录，`timings.csv` 里有原始行），加上 UE 侧取回和导入（含建 MI、P1 检查）。不含排队时间：基准是串行提交的，排队约等于 0。")
    L.append("- **人工修整时间**：作者在 UE 里检查每个道具、修到「能直接摆进关卡」所花的时间，手填在 `manual_fix.csv` 里；`usable=n` 表示修不好、要重做。")
    L.append("- **管线合计** = 机器时间 + 人工修整。**节省** = 1 − 管线合计 / 人工基线。")
    L.append("- **人工基线**：作者亲手用 DCC 做同一个道具，按工序计时（参考、建模、低模、UV、贴图、碰撞、LOD、导入建 MI、规范自查）。")
    L.append("")

    L.append("## 5. 局限（面试时要主动讲）")
    L.append("")
    L.append("- **质量只做了自动判定**：P1 规范检查、LOD / 碰撞 / 尺寸、概念图投影 IoU。造型好不好看、能不能上线，只能靠人工修整表里的 `usable` 列，主观、样本少。")
    L.append("- **「跑通」不等于「能用」**：重试用的投影 IoU 对细长物体会误判。本轮的 StreetLamp 就是这样：完整的那次被判失败，灯杆出画的那次反而通过了（见 [benchmark.md](benchmark.md) 第 4 节）。所以跑通率只是上限，真正的可用率要看 `usable` 列。")
    L.append("- **基线的代表性**：作者是程序出身，手做的耗时不等于专职 3D 美术的耗时（可能偏长）。另外基线道具是作者事先看过生成结果的，有学习效应。")
    L.append("- **样本量小**：20 个道具、单台机器、一次运行，没有统计显著性。只用固定 seed，没有覆盖 prompt 写法对结果的影响。")
    L.append("- **硬件是下限**：8 GB 显存要在 ComfyUI 和 meshgen 之间来回换模型，每次出模都要重新加载（热启动 20–30 s）。显存够大、模型常驻时，单资产机器时间还能再降不少。")
    L.append("- **贴图是投影烘焙**：Hunyuan3D 的贴图模型要 16 GB 以上显存，本机只用形体模型，BaseColor 来自概念图投影。背面和遮挡处的颜色是猜的，这部分通常要人工修。")
    L.append("- **只覆盖静态道具**：角色、带骨骼的资产、需要高精度硬表面倒角的资产不在本基准范围内。")
    L.append("")

    L.append("## 6. 其他模块的实测数字（不是本基准测的，汇总在这里方便引用）")
    L.append("")
    L.append(OTHER_MODULES)
    return "\n".join(L)


# ------------------------------------------------------------------ 入口
def build(repo: Path, run_id: str | None = None) -> dict[str, Any]:
    results_dir = repo / "benchmarks" / "results" / "p7"
    run_id = run_id or latest_run(results_dir)
    rd = results_dir / run_id
    run = json.loads((rd / "results.json").read_text("utf-8"))
    ue_path = rd / "ue_import.json"
    ue = json.loads(ue_path.read_text("utf-8")) if ue_path.is_file() else None
    manual = read_csv(rd / "manual_fix.csv")
    props_set = yaml.safe_load((repo / "benchmarks" / "props_20.yaml").read_text("utf-8"))
    props_tier = {p["id"]: p["tier"] for p in props_set["props"]}
    estimate = run.get("baseline_estimate") or props_set.get("baseline_estimate") or {}
    baseline = baseline_minutes(read_csv(repo / "benchmarks" / "baseline" / "timesheet.csv"))
    rows = prop_rows(run, ue, manual)
    summary = tier_summary(rows, baseline, props_tier, estimate)
    img = repo / "docs" / "img"
    chart_steps(rows, img / "metrics_steps.png")
    chart_vs_baseline(summary, img / "metrics_vs_baseline.png")
    md = render_md(run, rows, summary, baseline, estimate, f"benchmarks/results/p7/{run_id}", find_cold(results_dir))
    (repo / "docs" / "metrics.md").write_text(md + "\n", "utf-8")
    out = {"run_id": run_id, "summary": summary, "props": rows,
           "baseline": {"measured": bool(baseline), "props": baseline, "estimate": estimate}}
    (rd / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--run-id", default="")
    a = ap.parse_args()
    out = build(Path(a.repo), a.run_id or None)
    s = out["summary"]["all"]
    print(json.dumps({"run_id": out["run_id"], "ok": s["ok"], "n": s["n"], "machine_median_min": s["machine_median_min"],
                      "total_mean_min": s["total_mean_min"], "baseline_min": s["baseline_min"],
                      "baseline_measured": out["baseline"]["measured"], "saving": s["saving"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

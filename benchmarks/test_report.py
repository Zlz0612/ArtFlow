"""report.py 的单元测试：用合成数据覆盖「有基线 / 无基线 / 人工修整缺失 / 冷启动 / 重试」。

执行环境：容器内（和 report.py 同一个镜像）：
    python -m pytest /repo/benchmarks/test_report.py -q -p no:cacheprovider
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import report  # noqa: E402


def attempt(ok=True, concept=30.0, load=25.0, gen=45.0, blender=15.0, pack=0.6, iou=0.8):
    return {"ok": ok, "seed": 7, "concept_steps": {"queue_wait": 5.0, "preflight": 0.2, "comfyui_generate": concept},
            "mesh_steps": {"queue_wait": 3.0, "meshgen_generate": gen, "blender_process": blender, "texture_pack": pack},
            "meshgen_note": f"hunyuan3d load={load}s gen=5s", "quality": {"iou": iou, "lod_tris": [2500, 1250, 624]}}


def prop(pid, tier, asset, attempts):
    return {"id": pid, "tier": tier, "asset": asset, "ok": attempts[-1]["ok"], "first_pass": attempts[0]["ok"],
            "retries": len(attempts) - 1, "quality": attempts[-1]["quality"], "attempts": attempts,
            "mesh_job": f"mesh_{pid}", "concept_job": f"c_{pid}"}


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "benchmarks" / "baseline").mkdir(parents=True)
    (tmp_path / "docs" / "img").mkdir(parents=True)
    est = {"source": "测试估计", "minutes": {"simple": 180, "medium": 180, "complex": 180}}
    (tmp_path / "benchmarks" / "props_20.yaml").write_text(yaml.safe_dump({
        "baseline_estimate": est,
        "props": [{"id": "s01", "tier": "simple"}, {"id": "s02", "tier": "simple"},
                  {"id": "m01", "tier": "medium"}, {"id": "c01", "tier": "complex"}]}, allow_unicode=True), "utf-8")
    rd = tmp_path / "benchmarks" / "results" / "p7" / "p7_test"
    rd.mkdir(parents=True)
    props = [prop("s01", "simple", "Crate", [attempt(load=209.0, gen=230.0)]),       # 冷启动
             prop("s02", "simple", "Barrel", [attempt()]),
             prop("m01", "medium", "Stump", [attempt(ok=False, iou=0.2), attempt()]),  # 重试一次
             prop("c01", "complex", "Chair", [attempt(ok=False), attempt(ok=False), attempt(ok=False)])]
    (rd / "results.json").write_text(json.dumps({
        "run_id": "p7_test", "started_at": "2026-12-08T10:00:00", "machine": "office", "profile": "low",
        "gpu": {"name": "RTX", "vram_mb": 8192}, "retry": {"max_retries": 2, "min_iou": 0.4},
        "baseline_estimate": est, "props": props}, ensure_ascii=False), "utf-8")
    (rd / "ue_import.json").write_text(json.dumps({"results": [
        {"id": p, "ok": True, "steps_s": {"ue_fetch": 0.1, "ue_import": 1.5}, "lod_tris": [2500, 1250, 624],
         "collision": {"convex": 1}, "validation_counts": {"error": 0, "warning": 0}} for p in ("s01", "s02", "m01")]}), "utf-8")
    smoke = tmp_path / "benchmarks" / "results" / "p7" / "p7_smoke_x"
    smoke.mkdir()
    (smoke / "results.json").write_text(json.dumps({"started_at": "2099-01-01", "props": []}), "utf-8")
    return tmp_path


def write_manual(repo: Path, rows: list[dict]) -> None:
    path = repo / "benchmarks" / "results" / "p7" / "p7_test" / "manual_fix.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, ["prop_id", "manual_fix_min", "usable", "fixed_what"])
        w.writeheader()
        w.writerows(rows)


def test_latest_run_skips_smoke_and_prefers_full(repo):
    rd = repo / "benchmarks" / "results" / "p7"
    assert report.latest_run(rd, full_n=4) == "p7_test"
    later = rd / "p7_partial"          # 更新但只有 1 个道具：不能顶替完整的那轮
    later.mkdir()
    (later / "results.json").write_text(json.dumps({"started_at": "2030-01-01", "props": [{}]}), "utf-8")
    assert report.latest_run(rd, full_n=4) == "p7_test"
    assert report.latest_run(rd, full_n=99) == "p7_partial"   # 都不完整时取最新


def test_rows_group_steps_and_flag_cold(repo):
    out = report.build(repo)
    rows = {r["id"]: r for r in out["props"]}
    s02 = rows["s02"]["groups_s"]
    assert s02["concept"] == 30.0 and s02["load"] == 25.0 and s02["mesh"] == 20.0 and s02["blender"] == 15.0
    assert rows["s02"]["machine_s"] == pytest.approx(30 + 0.2 + 45 + 15 + 0.6 + 1.6, abs=0.1)  # 不含 queue_wait
    assert rows["s01"]["cold"] and not rows["s02"]["cold"]
    assert not rows["c01"]["cold"]        # 3 次重试各加载 25 s，合计 75 s 也不算冷启动
    # 重试的耗时也算进去：m01 两次尝试
    assert rows["m01"]["machine_s"] == pytest.approx(2 * (30 + 0.2 + 45 + 15 + 0.6) + 1.6, abs=0.1)
    assert rows["c01"]["retries"] == 2 and not rows["c01"]["ok"]


def test_no_baseline_marks_estimate(repo):
    out = report.build(repo)
    md = (repo / "docs" / "metrics.md").read_text("utf-8")
    assert not out["baseline"]["measured"]
    assert "基线为估计值" in md
    assert out["summary"]["simple"]["baseline_min"] == 180
    # 冷启动的 s01 不进均值：简单档只剩 s02
    assert out["summary"]["simple"]["machine_mean_min"] == pytest.approx(rows_machine(out, "s02") / 60, abs=0.01)
    assert (repo / "docs" / "img" / "metrics_steps.png").stat().st_size > 1000
    assert (repo / "docs" / "img" / "metrics_vs_baseline.png").stat().st_size > 1000


def rows_machine(out, pid):
    return next(r for r in out["props"] if r["id"] == pid)["machine_s"]


def test_manual_fix_missing_is_flagged(repo):
    write_manual(repo, [{"prop_id": "s01", "manual_fix_min": "10", "usable": "y", "fixed_what": "补背面颜色"}])
    out = report.build(repo)
    md = (repo / "docs" / "metrics.md").read_text("utf-8")
    assert "没填人工修整时间" in md
    assert not out["summary"]["all"]["total_complete"]
    assert "补背面颜色" in md


def test_measured_baseline_replaces_estimate(repo):
    p = repo / "benchmarks" / "baseline" / "timesheet.csv"
    p.write_text("prop_id,asset,step,tool,start,end,minutes,notes\n"
                 "s02,Barrel,02_modeling,Blender,09:00,10:30,,\n"
                 "s02,Barrel,04_uv,Blender,,,20,\n"
                 "m01,Stump,02_modeling,Blender,,,,没计时\n", "utf-8")
    write_manual(repo, [{"prop_id": x, "manual_fix_min": "5", "usable": "y", "fixed_what": ""}
                        for x in ("s01", "s02", "m01")])
    out = report.build(repo)
    s = out["summary"]["simple"]
    assert s["baseline_measured"] and s["baseline_min"] == 110.0   # 90 + 20
    assert not out["summary"]["medium"]["baseline_measured"]       # m01 那行没时间，不算已测
    assert s["total_complete"]
    assert s["saving"] == pytest.approx(1 - s["total_mean_min"] / 110.0, abs=1e-3)
    md = (repo / "docs" / "metrics.md").read_text("utf-8")
    assert "部分档位的基线为估计值" in md and "基线为估计值。** 作者还没有" not in md

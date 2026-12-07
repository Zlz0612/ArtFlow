"""P1 回归测试（在编辑器里运行）：生成测试资产 → 扫描比对 → 修复 → 复检 → 撤销 → 复检 → 不可撤销修复。

    from artflow.validation import selftest
    selftest.run()            # 结果写到 Saved/ArtFlow/validation_selftest.json，同时输出报告

验收口径（CLAUDE.md P1）：
1. 预置问题全部检出：每个测试资产「预期规则集合 == 实际规则集合」（多报、漏报都算失败），合规对照组 0 问题；
2. 修复后复检 0 错误：所有可自动修复的问题修复后消失；剩余 Error 只允许来自「不提供自动修复」的规则（逐条列出）；
3. Ctrl+Z 能撤销：执行一次 Undo 后复检，可撤销修复涉及的问题全部恢复。
"""

from __future__ import annotations

import json
import time
import traceback
from collections import defaultdict

import unreal

from . import engine, report, testdata
from .config import load_config
from .model import get_rule


def _by_asset(issues) -> dict[str, set]:
    out = defaultdict(set)
    for i in issues:
        out[i.asset].add(i.rule_id)
    return out


def compare(manifest: dict, issues) -> dict:
    found = _by_asset(issues)
    expected = {**manifest["assets"], **{k: v for k, v in manifest["folders"].items()}}
    missing, unexpected = [], []
    for asset, rules in expected.items():
        got = found.get(asset, set())
        for r in sorted(set(rules) - got):
            missing.append({"asset": asset, "rule": r})
        for r in sorted(got - set(rules)):
            unexpected.append({"asset": asset, "rule": r})
    # 扫描到但不在清单里的对象（例如意外产生的目录）
    for asset, got in found.items():
        if asset not in expected:
            for r in sorted(got):
                unexpected.append({"asset": asset, "rule": r, "note": "不在测试清单里"})
    covered = sorted({r for rules in expected.values() for r in rules})
    return {"missing": missing, "unexpected": unexpected, "rules_covered": covered,
            "expected_issue_count": sum(len(v) for v in expected.values())}


def _undo() -> bool:
    if hasattr(unreal, "ToolsetLibrary") and hasattr(unreal.ToolsetLibrary, "undo_transaction"):
        return bool(unreal.ToolsetLibrary.undo_transaction(False))
    unreal.SystemLibrary.execute_console_command(None, "TRANSACTION UNDO")
    return True


def run(regenerate: bool = True, irreversible: bool = True) -> dict:
    # 回归测试的预期基于团队标准：不读个人设置，否则谁关了某条规则就会出现假「漏检」
    cfg = load_config(include_user=False)
    out: dict = {"ok": False, "steps": {}}
    t0 = time.perf_counter()
    try:
        manifest = testdata.generate() if regenerate else json.loads(testdata.manifest_path().read_text("utf-8"))
        out["setup_errors"] = manifest["setup_errors"]
        out["notes"] = manifest.get("notes", [])
        roots = manifest["scan_roots"]

        # 1) 检出
        r1 = engine.scan(roots, cfg, show_progress=False)
        files = report.write_all(r1.to_dict(), engine.saved_dir() / "Reports", "selftest_1_initial")
        cmp1 = compare(manifest, r1.issues)
        out["steps"]["detect"] = {"counts": r1.counts(), "report": files, **cmp1, "rule_errors": r1.rule_errors,
                                  "pass": not cmp1["missing"] and not cmp1["unexpected"] and not r1.rule_errors}

        # 2) 可撤销修复 → 复检
        undoable = [i for i in r1.issues if i.fix_mode == "undoable"]
        fx = engine.fix(undoable, cfg, dry_run=False, allow_irreversible=False, show_progress=False)
        r2 = engine.scan(roots, cfg, show_progress=False)
        report.write_all(r2.to_dict(), engine.saved_dir() / "Reports", "selftest_2_after_fix")
        nontx = set(fx["non_transactional"])
        expected_nontx = set(manifest.get("non_transactional", []))
        fixed_keys = {a["issue"] for a in fx["applied"]}
        still = [i.key for i in r2.issues if i.key in fixed_keys]
        new_after_fix = [i.key for i in r2.issues if i.key not in {x.key for x in r1.issues}]
        remaining_errors = [i for i in r2.issues if i.severity == "error"]
        bad_remaining = [i.key for i in remaining_errors
                         if get_rule(i.rule_id).fix_mode == "undoable" and i.asset not in nontx]
        out["steps"]["fix"] = {
            "attempted": len(undoable), "applied": len(fx["applied"]), "failed": fx["failed"],
            "skipped_non_transactional": sorted(nontx), "expected_non_transactional": sorted(expected_nontx),
            "still_present": still, "new_issues_after_fix": new_after_fix,
            "remaining_errors": [{"key": i.key, "fix_mode": get_rule(i.rule_id).fix_mode} for i in remaining_errors],
            "pass": (not fx["failed"] and not still and not bad_remaining and not new_after_fix
                     and nontx == expected_nontx),
        }

        # 3) 撤销 → 复检：修复过的问题应全部回来
        undo_ok = _undo() if fx["transaction"] else False
        r3 = engine.scan(roots, cfg, show_progress=False)
        back = {i.key for i in r3.issues}
        not_restored = sorted(k for k in fixed_keys if k not in back)
        out["steps"]["undo"] = {"undo_called": undo_ok, "not_restored": not_restored,
                                "restored": len(fixed_keys) - len(not_restored), "pass": undo_ok and not not_restored}

        # 4) 不可撤销修复（重命名 / 删空目录 / 修 Redirector）
        if irreversible:
            irr = [i for i in r3.issues
                   if i.fix_mode == "irreversible" or (i.fix_mode == "undoable" and i.asset in nontx)]
            fx4 = engine.fix(irr, cfg, dry_run=False, allow_irreversible=True, show_progress=False)
            r4 = engine.scan(roots, cfg, show_progress=False)
            report.write_all(r4.to_dict(), engine.saved_dir() / "Reports", "selftest_4_after_irreversible")
            irr_keys = {i.key for i in irr}
            left = [i.key for i in r4.issues if i.key in irr_keys]
            out["steps"]["irreversible"] = {"attempted": len(irr), "applied": len(fx4["applied"]),
                                            "failed": fx4["failed"], "left": left, "log_file": fx4["log_file"],
                                            "pass": not fx4["failed"] and not left}
        out["ok"] = all(s.get("pass") for s in out["steps"].values()) and not out["setup_errors"]
    except Exception:  # noqa: BLE001
        out["error"] = traceback.format_exc()
    out["duration_s"] = round(time.perf_counter() - t0, 2)
    path = engine.saved_dir() / "validation_selftest.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    unreal.log(f"[ArtFlow] P1 回归测试 {'通过' if out['ok'] else '未通过'}，详情 {path}")
    return out

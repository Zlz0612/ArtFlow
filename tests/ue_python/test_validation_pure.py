"""P1 规范检查：不依赖编辑器的单元测试（配置、分类、规则注册、报告）。

执行环境：容器内（scripts/Run-ArtFlow.ps1 -Mode Smoke 会跑）或任意 Python 3.11：
    python -m unittest discover -s tests/ue_python -v
用 MagicMock 顶替 unreal 模块，只测纯逻辑；规则在真实资产上的行为由编辑器内回归测试 selftest.py 覆盖。
"""

from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ue" / "ArtFlowDemo" / "Plugins" / "ArtFlow" / "Content" / "Python"))
sys.modules.setdefault("unreal", mock.MagicMock(name="unreal"))

from artflow.validation import classify, model, report  # noqa: E402
from artflow.validation.config import deep_merge, load_config  # noqa: E402


class ConfigTest(unittest.TestCase):
    def test_default_config_loads(self):
        cfg = load_config(override_path=Path("__none__.yaml"))
        self.assertEqual(cfg.get("mesh.tiers.prop_small.max_tris"), 3000)
        self.assertEqual(cfg.get("texture.max_size.hero"), 4096)
        self.assertIsNone(cfg.get("not.exist"))

    def test_deep_merge_overrides_dicts_and_replaces_lists(self):
        base = {"a": {"b": 1, "c": [1, 2]}, "d": 1}
        out = deep_merge(base, {"a": {"c": [9]}, "e": 2})
        self.assertEqual(out, {"a": {"b": 1, "c": [9]}, "d": 1, "e": 2})
        self.assertEqual(base["a"]["c"], [1, 2], "不能修改原字典")

    def test_override_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "o.yaml"
            p.write_text("mesh:\n  tiers:\n    prop_small: {max_tris: 1234}\nrules:\n  TEX-011: {enabled: false}\n",
                         encoding="utf-8")
            cfg = load_config(override_path=p)
            self.assertEqual(cfg.get("mesh.tiers.prop_small.max_tris"), 1234)
            self.assertEqual(cfg.get("mesh.tiers.prop_small.size_cm"), [5, 80], "未覆盖的键保留默认值")
            self.assertFalse(cfg.rule_override("TEX-011")["enabled"])


class ClassifyTest(unittest.TestCase):
    cfg = load_config(override_path=Path("__none__.yaml"))

    def test_texture_usage_longest_suffix_wins(self):
        self.assertEqual(classify.texture_usage("/Game/A/T_Brick_N_GL.T_Brick_N_GL", self.cfg), "normal_gl")
        self.assertEqual(classify.texture_usage("/Game/A/T_Brick_N.T_Brick_N", self.cfg), "normal")
        self.assertEqual(classify.texture_usage("/Game/A/T_Brick_ORM", self.cfg), "orm")
        self.assertIsNone(classify.texture_usage("/Game/A/T_Brick", self.cfg))

    def test_texture_usage_by_path(self):
        self.assertEqual(classify.texture_usage("/Game/ArtFlow/UI/T_Icon_N", self.cfg), "ui")
        self.assertEqual(classify.texture_usage("/Game/ArtFlow/VFX/T_Smoke_D", self.cfg), "vfx")
        self.assertEqual(classify.texture_usage("/Game/ArtFlow/VFX/T_Smoke_N", self.cfg), "normal")

    def test_prefix(self):
        self.assertTrue(classify.has_valid_prefix("SM_Box", "StaticMesh", self.cfg))
        self.assertFalse(classify.has_valid_prefix("Box", "StaticMesh", self.cfg))
        self.assertIsNone(classify.has_valid_prefix("X", "SomeUnknownClass", self.cfg))
        self.assertEqual(classify.suggest_prefixed_name("Tex_Wood_D", "Texture2D", self.cfg), "T_Wood_D")
        self.assertEqual(classify.suggest_prefixed_name("Wood_D", "Texture2D", self.cfg), "T_Wood_D")

    def test_sanitize(self):
        self.assertEqual(classify.sanitize_name("T_Bad-Name_D"), "T_Bad_Name_D")
        self.assertEqual(classify.sanitize_name("T_木箱_D"), "T_D")
        self.assertEqual(classify.sanitize_name("木箱"), "Renamed")

    def test_patterns(self):
        self.assertTrue(classify.matches_any("MI_Crate_Inst", self.cfg.get("naming.default_name_patterns")))
        self.assertTrue(classify.matches_any("NewMaterial", self.cfg.get("naming.default_name_patterns")))
        self.assertFalse(classify.matches_any("MI_Crate", self.cfg.get("naming.default_name_patterns")))
        self.assertTrue(classify.matches_any("SM_Crate_final", self.cfg.get("naming.version_suffix_patterns")))
        self.assertTrue(classify.matches_any("SM_Crate_v3", self.cfg.get("naming.version_suffix_patterns")))
        self.assertFalse(classify.matches_any("SM_Crate_Valve", self.cfg.get("naming.version_suffix_patterns")))

    def test_dimensions_and_pot(self):
        self.assertEqual(classify.parse_dimensions("2048x1024"), (2048, 1024))
        self.assertEqual(classify.parse_dimensions("512x512x1"), (512, 512))
        self.assertIsNone(classify.parse_dimensions(None))
        self.assertTrue(classify.is_power_of_two(1024))
        self.assertFalse(classify.is_power_of_two(1000))

    def test_mesh_tier_order(self):
        tag = self.cfg.get("mesh.tier_metadata_tag")
        self.assertEqual(classify.mesh_tier("/Game/A/SM_X", {tag: "hero"}, 10, self.cfg), ("hero", "metadata"))
        self.assertEqual(classify.mesh_tier("/Game/Hero/SM_X", {}, 10, self.cfg), ("hero", "path"))
        self.assertEqual(classify.mesh_tier("/Game/A/SM_X", {}, 40, self.cfg), ("prop_small", "size"))
        self.assertEqual(classify.mesh_tier("/Game/A/SM_X", {}, 200, self.cfg), ("prop_medium", "size"))
        self.assertEqual(classify.mesh_tier("/Game/A/SM_X", {}, 99999, self.cfg), ("prop_large", "size"))

    def test_lod_ratio(self):
        self.assertEqual(classify.lod_ratio_violations([1000, 500, 250], 0.6), [])
        self.assertEqual(classify.lod_ratio_violations([1000, 900, 300], 0.6), [(1, 900, 1000)])


class RegistryTest(unittest.TestCase):
    def test_rule_set(self):
        from artflow.validation import rules  # noqa: F401  导入即注册

        all_rules = model.all_rules()
        self.assertGreaterEqual(len(all_rules), 40)
        ids = [r.id for r in all_rules]
        self.assertEqual(len(ids), len(set(ids)))
        for r in all_rules:
            self.assertIn(r.severity, model.SEVERITIES)
            self.assertTrue(r.title)
            if r.fix_mode:
                self.assertIsNotNone(r.fix_fn, f"{r.id} 声明可修复但没有 fixer")
            else:
                self.assertIsNone(r.fix_fn)
        by_cat = {c: sum(1 for r in all_rules if r.category == c) for c in model.CATEGORIES}
        self.assertTrue(all(v > 0 for v in by_cat.values()), by_cat)

    def test_folder_rules_only_apply_to_folders(self):
        from artflow.validation import rules  # noqa: F401

        r_folder = model.get_rule("DIR-003")
        r_any = model.get_rule("NAME-004")
        self.assertTrue(r_folder.applies(model.FOLDER))
        self.assertFalse(r_folder.applies("Texture2D"))
        self.assertFalse(r_any.applies(model.FOLDER))
        self.assertTrue(r_any.applies("Texture2D"))

    def test_normalize_findings(self):
        self.assertEqual(model.normalize_findings(["a", ("b", {"x": 1}), ("c",)]),
                         [("a", {}), ("b", {"x": 1}), ("c", {})])


class ReportTest(unittest.TestCase):
    def _result(self):
        return {
            "roots": ["/Game/ArtFlow"], "config_sources": ["default"], "started_at": "2026-12-07T10:00:00",
            "duration_s": 1.2, "asset_count": 2, "folder_count": 1, "cancelled": False,
            "counts": {"error": 1, "warning": 1, "info": 0},
            "issues": [
                {"rule_id": "TEX-003", "severity": "error", "category": "texture", "asset": "/Game/A/T_<x>_N.T",
                 "asset_class": "Texture2D", "message": "sRGB 错 <script>", "fix_mode": "undoable", "data": {}},
                {"rule_id": "NAME-004", "severity": "warning", "category": "naming", "asset": "/Game/A/MI_Inst",
                 "asset_class": "MaterialInstanceConstant", "message": "默认名", "fix_mode": None, "data": {}},
            ],
            "rule_errors": [], "rules": [{"id": "TEX-003", "title": "sRGB 与用途一致"}],
        }

    def test_html_escapes_and_counts(self):
        html = report.render_html(self._result())
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("sRGB 错 <script>", html)
        self.assertIn("可修复 · 可撤销", html)

    def test_csv(self):
        with tempfile.TemporaryDirectory() as d:
            p = report.write_csv(self._result(), Path(d) / "r.csv")
            with open(p, encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["rule_id"] for r in rows], ["TEX-003", "NAME-004"], "按严重度排序")
            self.assertEqual(rows[0]["fixable"], "yes")
            self.assertEqual(rows[0]["title"], "sRGB 与用途一致")


if __name__ == "__main__":
    unittest.main()

"""P1 规则设置（个人设置层 + 设置面板数据模型）的单元测试。

执行环境：容器内（Run-ArtFlow.ps1 -Mode Smoke）或任意 Python 3.11+：
    python -m unittest discover -s tests/ue_python -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ue" / "ArtFlowDemo" / "Plugins" / "ArtFlow" / "Content" / "Python"))
sys.modules.setdefault("unreal", mock.MagicMock(name="unreal"))

from artflow.validation import model, settings  # noqa: E402
from artflow.validation.config import _read_yaml, load_config  # noqa: E402

NO_PROJECT = Path("__no_project__.yaml")

RULES = [
    {"id": "TEX-002", "severity": "error", "locked": False, "lock_reason": ""},
    {"id": "TEX-011", "severity": "info", "locked": False, "lock_reason": ""},
    {"id": "MAT-007", "severity": "error", "locked": True, "lock_reason": "硬件上限"},
]


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.dir = Path(self._dir.name)
        self.user = self.dir / "Saved" / "validation.user.yaml"
        self.project = self.dir / "project.yaml"

    def tearDown(self):
        self._dir.cleanup()

    def cfg(self, project=None):
        return load_config(override_path=project or NO_PROJECT, user_path=self.user)

    def model_(self, project=None):
        return settings.SettingsModel.from_config(self.cfg(project), RULES)


class LayerTest(_Tmp):
    def test_three_layers_merge_in_order(self):
        self.project.write_text("texture:\n  max_size:\n    default: 1024\n    hero: 2048\n", encoding="utf-8")
        self.user.parent.mkdir(parents=True)
        self.user.write_text("texture:\n  max_size:\n    default: 512\n", encoding="utf-8")
        cfg = self.cfg(self.project)
        self.assertEqual(cfg.get("texture.max_size.default"), 512, "个人设置覆盖项目设置")
        self.assertEqual(cfg.get("texture.max_size.hero"), 2048, "项目设置覆盖内置默认")
        self.assertEqual(cfg.get("texture.max_size.vfx"), 1024, "其余保持内置默认")
        self.assertEqual(settings.get_value(cfg.base_data, "texture.max_size.default"), 1024, "基准不含个人设置")

    def test_include_user_false(self):
        self.user.parent.mkdir(parents=True)
        self.user.write_text("mesh:\n  min_lods: 1\n", encoding="utf-8")
        cfg = load_config(override_path=NO_PROJECT, user_path=self.user, include_user=False)
        self.assertEqual(cfg.get("mesh.min_lods"), 3)


class ParseTest(unittest.TestCase):
    def test_parse(self):
        s = settings.item("texture.max_size.default")
        self.assertEqual(settings.parse_value(s, " 1024 "), (1024, ""))
        self.assertEqual(settings.parse_value(s, "1,024"), (1024, ""))
        self.assertIn("2 的幂", settings.parse_value(s, "1000")[1])
        self.assertIn("范围", settings.parse_value(s, "16384")[1])
        self.assertEqual(settings.parse_value(s, "abc")[1], "请输入数字")
        self.assertEqual(settings.parse_value(s, "")[1], "不能为空")
        self.assertEqual(settings.parse_value(settings.item("mesh.min_lods"), "2.5")[1], "请输入整数")
        self.assertEqual(settings.parse_value(settings.item("mesh.lod_max_ratio"), "0.5"), (0.5, ""))

    def test_every_setting_key_exists_in_default_config(self):
        cfg = load_config(override_path=NO_PROJECT, user_path=Path("__no_user__.yaml"))
        for s in settings.SETTINGS:
            value = settings.get_value(cfg.data, s.key)
            self.assertIsNotNone(value, s.key)
            if not s.locked:
                self.assertEqual(settings.parse_value(s, settings.format_value(s, value))[1], "",
                                 f"默认值本身要能通过校验：{s.key}={value}")


class ModelTest(_Tmp):
    def test_only_diffs_are_saved(self):
        m = self.model_()
        self.assertEqual(m.set_text("mesh.tiers.prop_small.max_tris", "2000"), "")
        self.assertEqual(m.set_text("mesh.min_lods", "3"), "", "与默认相同")
        self.assertEqual(m.set_rule("TEX-011", enabled=False), "")
        self.assertEqual(m.set_rule("TEX-002", severity="warning"), "")
        self.assertTrue(m.has_unsaved())
        m.save(self.user)
        data = _read_yaml(self.user)
        self.assertEqual(data, {"mesh": {"tiers": {"prop_small": {"max_tris": 2000}}},
                                "rules": {"TEX-011": {"enabled": False}, "TEX-002": {"severity": "warning"}}})
        self.assertTrue(self.user.read_text(encoding="utf-8").startswith("# ArtFlow"))
        self.assertFalse(m.has_unsaved())
        cfg = self.cfg()
        self.assertEqual(cfg.get("mesh.tiers.prop_small.max_tris"), 2000)
        self.assertEqual(cfg.get("mesh.tiers.prop_medium.max_tris"), 10000)
        self.assertEqual(m.modified_count(), 3)

    def test_reset_all_deletes_user_file(self):
        m = self.model_()
        m.set_text("texture.max_size.vfx", "512")
        m.save(self.user)
        self.assertTrue(self.user.is_file())
        m2 = self.model_()
        self.assertEqual(m2.value("texture.max_size.vfx"), 512)
        m2.reset_all()
        m2.save(self.user)
        self.assertFalse(self.user.exists(), "全部恢复默认后个人文件应被删除")

    def test_list_element_pair(self):
        m = self.model_()
        m.set_text("mesh.lightmap_resolution#1", "512")
        m.save(self.user)
        self.assertEqual(_read_yaml(self.user), {"mesh": {"lightmap_resolution": [16, 512]}})
        m.set_text("mesh.lightmap_resolution#0", "1024")
        self.assertTrue(any("不能大于" in p for p in m.validate()))
        with self.assertRaises(ValueError):
            m.save(self.user)
        m.set_text("mesh.lightmap_resolution#1", "256")
        m.set_text("mesh.lightmap_resolution#0", "16")
        m.save(self.user)
        self.assertFalse(self.user.exists(), "改回默认后列表项不再写入")

    def test_invalid_input_blocks_save(self):
        m = self.model_()
        self.assertIn("2 的幂", m.set_text("texture.max_size.default", "1000"))
        with self.assertRaises(ValueError):
            m.save(self.user)
        m.discard()
        self.assertEqual(m.validate(), [])

    def test_locked(self):
        m = self.model_()
        self.assertIn("已锁定", m.set_text("material.max_samplers", "32"))
        self.assertIn("已锁定", m.set_rule("MAT-007", enabled=False))
        self.assertEqual(m.rule_state("MAT-007"), settings.RuleState(True, "error"))

    def test_project_default_follows(self):
        """没被个人改过的项跟随项目默认变化。"""
        m = self.model_()
        m.set_text("mesh.min_lods", "2")
        m.save(self.user)
        self.project.write_text("mesh:\n  max_uv_channels: 4\n", encoding="utf-8")
        cfg = self.cfg(self.project)
        self.assertEqual(cfg.get("mesh.max_uv_channels"), 4)
        self.assertEqual(cfg.get("mesh.min_lods"), 2)

    def test_keeps_unknown_user_keys(self):
        self.user.parent.mkdir(parents=True)
        self.user.write_text("directory:\n  allowed_roots: [/Game/Mine]\nrules:\n  XYZ-001: {enabled: false}\n",
                             encoding="utf-8")
        m = self.model_()
        m.set_rule("TEX-011", enabled=False)
        m.save(self.user)
        data = _read_yaml(self.user)
        self.assertEqual(data["directory"], {"allowed_roots": ["/Game/Mine"]})
        self.assertEqual(data["rules"], {"XYZ-001": {"enabled": False}, "TEX-011": {"enabled": False}})


class LockEnforcedTest(unittest.TestCase):
    """引擎侧：锁定规则无视配置。"""

    def test_locked_rule_ignores_config(self):
        cfg = load_config(override_path=NO_PROJECT, user_path=Path("__no_user__.yaml"),
                          extra={"rules": {"T-1": {"enabled": False, "severity": "info"},
                                           "T-2": {"enabled": False, "severity": "bogus"}}})
        locked = model.Rule("T-1", "texture", "error", "t", lambda c: (), lock_reason="硬限制")
        free = model.Rule("T-2", "texture", "warning", "t", lambda c: ())
        self.assertTrue(model.is_enabled(locked, cfg))
        self.assertEqual(model.effective_severity(locked, cfg), "error")
        self.assertFalse(model.is_enabled(free, cfg))
        self.assertEqual(model.effective_severity(free, cfg), "warning", "非法严重度回退为规则默认")


if __name__ == "__main__":
    unittest.main()

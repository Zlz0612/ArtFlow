"""P6 后台拉取器的纯逻辑单元测试（unreal 模块用 mock 顶替）。

执行环境：容器内（Run-ArtFlow.ps1 -Mode Smoke）或任意 Python 3.11+：
    python -m unittest discover -s tests/ue_python -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ue" / "ArtFlowDemo" / "Plugins" / "ArtFlow" / "Content" / "Python"))
sys.modules.setdefault("unreal", mock.MagicMock(name="unreal"))

from artflow import autoimport  # noqa: E402
from artflow.importers import generated  # noqa: E402


class SettingsTest(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ArtFlow", "autoimport.json")
            self.assertEqual(autoimport.load_settings(path), {"enabled": False, "interval_s": 10.0})
            autoimport.save_settings({"enabled": True, "interval_s": 1}, path)
            s = autoimport.load_settings(path)
            self.assertTrue(s["enabled"])
            self.assertEqual(s["interval_s"], autoimport.MIN_INTERVAL_S)   # 下限保护

    def test_corrupt_file_falls_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.json")
            Path(path).write_text("{not json", "utf-8")
            self.assertFalse(autoimport.load_settings(path)["enabled"])


class PickTest(unittest.TestCase):
    def test_pick_skips_failed(self):
        pending = [{"job_id": "a"}, {"job_id": "b"}]
        self.assertEqual(autoimport.pick_next(pending, set())["job_id"], "a")
        self.assertEqual(autoimport.pick_next(pending, {"a"})["job_id"], "b")
        self.assertIsNone(autoimport.pick_next(pending, {"a", "b"}))


class ResolveFilesTest(unittest.TestCase):
    def test_exchange_then_http(self):
        with tempfile.TemporaryDirectory() as ex:
            os.makedirs(os.path.join(ex, "jobs", "j1"))
            Path(ex, "jobs", "j1", "T_A_Concept_D.png").write_bytes(b"png")
            job = {"job_id": "j1", "outputs": [
                {"file": "T_A_Concept_D.png", "path": "jobs/j1/T_A_Concept_D.png", "url": "/jobs/j1/files/T_A_Concept_D.png"}]}
            files, via = autoimport.resolve_files(job, ex, lambda u, d: d, "/dl")
            self.assertEqual(via, "exchange")
            self.assertTrue(files["T_A_Concept_D.png"].endswith("T_A_Concept_D.png"))

            calls = []
            files, via = autoimport.resolve_files(job, os.path.join(ex, "nope"),
                                                  lambda u, d: calls.append(u) or d, "/dl")
            self.assertEqual(via, "http")
            self.assertEqual(calls, ["/jobs/j1/files/T_A_Concept_D.png"])


class JobFolderTest(unittest.TestCase):
    def test_legacy_and_batch(self):
        self.assertEqual(generated.job_folder("concept_20261207_101010_abc"),
                         "/Game/ArtFlow/Generated/20261207/concept_20261207_101010_abc")
        self.assertEqual(generated.job_folder("batch_1f0e77aa_01a", "2026-12-08T03:04:05.000+00:00"),
                         "/Game/ArtFlow/Generated/20261208/batch_1f0e77aa_01a")


if __name__ == "__main__":
    unittest.main()

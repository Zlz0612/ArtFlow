"""P1 验收：在正在运行的 UE 编辑器里跑规范检查回归测试。

执行环境：UE 编辑器内（由 scripts/ue_exec.py -f 发送，或 Run-ArtFlow.ps1 -Mode UETest）。
流程：重建「故意不合规」测试资产 → 检出对比 → 可撤销修复 → 复检 → Ctrl+Z 撤销 → 复检 → 不可撤销修复 → 复检。
失败时抛异常，ue_exec.py 以非 0 退出码返回。
"""

import json

from artflow import validation
from artflow.validation import selftest

validation.reload()
out = selftest.run(regenerate=True, irreversible=True)

steps = out.get("steps", {})
print("[ArtFlow] ===== P1 回归测试 =====")
for name, s in steps.items():
    brief = {k: v for k, v in s.items() if k not in ("report", "rules_covered")}
    print(f"[ArtFlow] {name}: {'PASS' if s.get('pass') else 'FAIL'} "
          + json.dumps(brief, ensure_ascii=False)[:2000])
for note in out.get("notes", []):
    print(f"[ArtFlow] note: {note}")
if out.get("setup_errors"):
    print("[ArtFlow] setup_errors: " + json.dumps(out["setup_errors"], ensure_ascii=False))
if out.get("error"):
    print(out["error"])
print(f"[ArtFlow] 总耗时 {out.get('duration_s')}s，结果 {'通过' if out.get('ok') else '未通过'}")
if not out.get("ok"):
    raise SystemExit("P1 回归测试未通过，详见 Saved/ArtFlow/validation_selftest.json")

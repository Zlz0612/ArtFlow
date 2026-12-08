"""P5 验收：在正在运行的 UE 编辑器里跑 Agent 工具冒烟测试。

执行环境：UE 编辑器内（由 scripts/ue_exec.py -f 发送，或 Run-ArtFlow.ps1 -Mode UETest -Phase P5）。
失败时抛异常，ue_exec.py 以非 0 退出码返回。
"""

import importlib
import json

import artflow.selftest_p5 as t

importlib.reload(t)
out = t.run()
print("[ArtFlow] ===== P5 Agent 工具冒烟测试 =====")
for name, s in out["checks"].items():
    print(f"[ArtFlow] {name}: {'PASS' if s['pass'] else 'FAIL'} " + json.dumps(s, ensure_ascii=False)[:1500])
print(f"[ArtFlow] 总耗时 {out['duration_s']}s，结果 {'通过' if out['ok'] else '未通过'}")
if not out["ok"]:
    raise SystemExit("P5 冒烟测试未通过，详见 Saved/ArtFlow/p5_selftest.json")

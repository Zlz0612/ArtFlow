"""UE 侧冒烟：在无头编辑器（UnrealEditor-Cmd -run=pythonscript）里执行。

执行环境：UE 5.8 内置 Python。只用标准库和 unreal 模块。
结果写到 <工程>/Saved/ArtFlow/ue_smoke.json，由 Run-ArtFlow.ps1 -Mode Smoke -WithUE 读取。
"""

import json
import sys
import traceback
from pathlib import Path

import unreal

result = {"ok": False}
try:
    import artflow

    result.update(
        ok=True,
        version=artflow.__version__,
        artflow_file=artflow.__file__,
        engine=unreal.SystemLibrary.get_engine_version(),
        python=sys.version.split()[0],
    )
    try:
        enabled = set(unreal.PluginBlueprintLibrary.get_enabled_plugin_names())
        result["mcp_plugin_enabled"] = "ModelContextProtocol" in enabled
        result["toolset_registry_enabled"] = "ToolsetRegistry" in enabled
    except Exception as exc:  # 该 API 不存在时不影响 import 结论
        result["plugin_query_error"] = repr(exc)
except Exception:
    result["error"] = traceback.format_exc()

saved = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()))
out = saved / "ArtFlow" / "ue_smoke.json"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
unreal.log(f"[ArtFlow] ue_smoke 结果: {result}")

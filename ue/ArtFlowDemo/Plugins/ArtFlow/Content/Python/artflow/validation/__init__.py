"""ArtFlow 资产规范检查（P1）。

常用入口（编辑器 Python 控制台）：

    from artflow import validation as v
    r = v.scan_and_report(["/Game/ArtFlow"])           # 扫描并输出 HTML / CSV / JSON 报告
    v.fix_last(dry_run=True)                           # 预览修复
    v.fix_last(dry_run=False)                          # 执行可撤销修复（Ctrl+Z 撤回）
    v.fix_last(dry_run=False, allow_irreversible=True) # 连同重命名 / 删空目录等一起修
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from .config import Config, cached_config, load_config  # noqa: F401
from .model import Issue, all_rules  # noqa: F401

_LAST: dict = {"result": None, "report": None}


def scan(paths: Iterable[str], cfg: Optional[Config] = None, **kwargs):
    from . import engine

    result = engine.scan(paths, cfg or load_config(), **kwargs)
    _LAST["result"] = result
    return result


def scan_and_report(paths: Iterable[str], cfg: Optional[Config] = None, stem: Optional[str] = None,
                    open_report: bool = False, **kwargs) -> dict:
    """扫描并写报告到 Saved/ArtFlow/Reports/。返回 {result, files}。"""
    from . import engine, report

    result = scan(paths, cfg, **kwargs)
    files = report.write_all(result.to_dict(), engine.saved_dir() / "Reports",
                             stem or f"validation_{datetime.now():%Y%m%d_%H%M%S}")
    _LAST["report"] = files
    engine._log(f"报告：{files['html']}")
    if open_report:
        import webbrowser

        webbrowser.open(files["html"])
    return {"result": result, "files": files}


def last_result():
    return _LAST["result"]


def last_report() -> Optional[dict]:
    return _LAST["report"]


def fix(issues, cfg: Optional[Config] = None, dry_run: bool = True, allow_irreversible: bool = False, **kwargs) -> dict:
    from . import engine

    return engine.fix(issues, cfg or load_config(), dry_run=dry_run, allow_irreversible=allow_irreversible, **kwargs)


def fix_last(rule_ids: Optional[Iterable[str]] = None, dry_run: bool = True, allow_irreversible: bool = False) -> dict:
    """修复上一次扫描里的问题（可按规则过滤）。"""
    result = _LAST["result"]
    if result is None:
        raise RuntimeError("还没有扫描结果，先调用 scan / scan_and_report")
    ids = set(rule_ids) if rule_ids else None
    issues = [i for i in result.issues if i.fixable and (ids is None or i.rule_id in ids)]
    return fix(issues, dry_run=dry_run, allow_irreversible=allow_irreversible)


def rule_table() -> list[dict]:
    from . import rules  # noqa: F401

    return [r.meta() for r in all_rules()]


def reload() -> None:
    """开发期热重载整个 validation 包（规则注册表会先清空）。"""
    import importlib
    import sys

    from . import model

    model.clear_registry()
    names = sorted((n for n in sys.modules if n.startswith(__name__ + ".")), key=len, reverse=True)
    for n in names:
        if n.endswith((".model", ".data_validation", ".ui")):
            continue  # model 持有注册表；含 @unreal.uclass 的模块重载会重复定义 UClass
        importlib.reload(sys.modules[n])
    importlib.reload(sys.modules[__name__])

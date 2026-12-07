"""扫描与修复（编辑器内运行）。

- 扫描：收集资产 / 目录 → 逐条规则 check → ScanResult；ScopedSlowTask 显示进度，可取消。
- 修复：可撤销的修复全部包在一个 ScopedEditorTransaction 里（一次 Ctrl+Z 全部撤回）；
  不可撤销的（重命名、删空目录、修 Redirector）默认不执行，显式允许后才执行，并写反向操作日志。
- 所有写操作都支持 dry_run。
"""

from __future__ import annotations

import json
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

import unreal

from . import classify
from .config import Config, load_config
from .model import FOLDER, Issue, all_rules, effective_severity, get_rule, is_enabled, normalize_findings

LOG_PREFIX = "[ArtFlow]"
REDIRECTOR = "ObjectRedirector"


def _log(msg: str) -> None:
    unreal.log(f"{LOG_PREFIX} {msg}")


def _warn(msg: str) -> None:
    unreal.log_warning(f"{LOG_PREFIX} {msg}")


def saved_dir() -> Path:
    return Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())) / "ArtFlow"


def asset_registry():
    return unreal.AssetRegistryHelpers.get_asset_registry()


def hard_dep_options(soft: bool = False) -> unreal.AssetRegistryDependencyOptions:
    opts = unreal.AssetRegistryDependencyOptions()
    opts.set_editor_property("include_hard_package_references", True)
    opts.set_editor_property("include_soft_package_references", soft)
    opts.set_editor_property("include_searchable_names", False)
    opts.set_editor_property("include_soft_management_references", False)
    opts.set_editor_property("include_hard_management_references", False)
    return opts


# ======================================================================== 上下文

class ScanCache:
    """一次扫描内共享的缓存（引用关系、项目设置等），避免重复查询。"""

    def __init__(self):
        self._referencers: dict[str, list[str]] = {}
        self._dependencies: dict[tuple, list[str]] = {}
        self._cvars: dict[str, Optional[str]] = {}
        self.extra: dict = {}

    def referencers(self, package_name: str, soft: bool = True) -> list[str]:
        key = f"{package_name}|{soft}"
        if key not in self._referencers:
            refs = asset_registry().get_referencers(package_name, hard_dep_options(soft)) or []
            self._referencers[key] = [str(r) for r in refs if str(r) != package_name]
        return self._referencers[key]

    def dependencies(self, package_name: str, soft: bool = False) -> list[str]:
        key = (package_name, soft)
        if key not in self._dependencies:
            deps = asset_registry().get_dependencies(package_name, hard_dep_options(soft)) or []
            self._dependencies[key] = [str(d) for d in deps if str(d) != package_name]
        return self._dependencies[key]

    def cvar(self, name: str) -> Optional[str]:
        """读取 ini 里的渲染设置（[/Script/Engine.RendererSettings]）。读不到返回 None。"""
        if name not in self._cvars:
            value = None
            try:
                value = unreal.SystemLibrary.get_console_variable_int_value(name)
            except Exception:  # noqa: BLE001  某些 cvar 在编辑器里不存在
                value = None
            self._cvars[name] = None if value is None else str(value)
        return self._cvars[name]


class AssetContext:
    """一个被检查对象（资产或目录）的上下文。资产对象按需加载。"""

    def __init__(self, cfg: Config, cache: ScanCache, *, asset_data=None, folder: Optional[str] = None):
        self.cfg = cfg
        self.cache = cache
        self.asset_data = asset_data
        self._obj = None
        self._metadata = None
        if folder is not None:
            self.class_name = FOLDER
            self.object_path = folder
            self.package_name = folder
            self.package_path = folder.rsplit("/", 1)[0]
            self.name = folder.rsplit("/", 1)[-1]
        else:
            self.class_name = str(asset_data.asset_class_path.asset_name)
            self.package_name = str(asset_data.package_name)
            self.package_path = str(asset_data.package_path)
            self.name = str(asset_data.asset_name)
            self.object_path = f"{self.package_name}.{self.name}"

    # ---- 懒加载
    @property
    def obj(self):
        if self._obj is None and self.class_name != FOLDER:
            self._obj = self.asset_data.get_asset()
        return self._obj

    @property
    def metadata(self) -> dict:
        if self._metadata is None:
            self._metadata = {}
            if self.obj is not None:
                tags = unreal.EditorAssetLibrary.get_metadata_tag_values(self.obj) or {}
                self._metadata = {str(k): str(v) for k, v in tags.items()}
        return self._metadata

    def tag(self, name: str) -> Optional[str]:
        """资产注册表标签（不加载资产）。"""
        if self.asset_data is None:
            return None
        value = self.asset_data.get_tag_value(name)
        return None if value is None else str(value)

    def prop(self, name: str, obj=None):
        return (obj or self.obj).get_editor_property(name)

    @classmethod
    def for_path(cls, path: str, cfg: Config, cache: Optional[ScanCache] = None) -> "AssetContext":
        """按路径重新取上下文（修复时用）。资产被重命名过会跟随 Redirector。"""
        cache = cache or ScanCache()
        if "." not in path.rsplit("/", 1)[-1]:
            if unreal.EditorAssetLibrary.does_directory_exist(path):
                return cls(cfg, cache, folder=path)
            path = f"{path}.{path.rsplit('/', 1)[-1]}"
        obj = unreal.load_asset(path)
        if obj is None:
            raise LookupError(f"资产不存在：{path}")
        data = unreal.EditorAssetLibrary.find_asset_data(obj.get_path_name())
        ctx = cls(cfg, cache, asset_data=data)
        ctx._obj = obj
        return ctx


# ======================================================================== 扫描

class ScanResult:
    def __init__(self, roots: list[str], cfg: Config):
        self.roots = roots
        self.cfg_sources = cfg.sources
        self.issues: list[Issue] = []
        self.rule_errors: list[dict] = []   # 规则本身抛异常（不是资产问题），单独列出
        self.asset_count = 0
        self.folder_count = 0
        self.started_at = datetime.now()
        self.duration_s = 0.0
        self.cancelled = False

    def counts(self) -> dict:
        out = {"error": 0, "warning": 0, "info": 0}
        for i in self.issues:
            out[i.severity] = out.get(i.severity, 0) + 1
        return out

    def to_dict(self) -> dict:
        return {
            "roots": self.roots,
            "config_sources": self.cfg_sources,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "duration_s": round(self.duration_s, 3),
            "asset_count": self.asset_count,
            "folder_count": self.folder_count,
            "cancelled": self.cancelled,
            "counts": self.counts(),
            "issues": [i.to_dict() for i in self.issues],
            "rule_errors": self.rule_errors,
            "rules": [r.meta() for r in all_rules()],
        }


def _excluded(path: str, cfg: Config) -> bool:
    return any(path.startswith(p) for p in (cfg.get("scan.exclude_prefixes") or ()))


def collect(paths: Iterable[str], cfg: Config) -> tuple[list, list[str]]:
    """把用户给的路径（目录或资产）展开成 AssetData 列表和目录列表。"""
    reg = asset_registry()
    assets, folders, seen = [], [], set()
    for raw in paths:
        p = str(raw).rstrip("/")
        if not p:
            continue
        if unreal.EditorAssetLibrary.does_directory_exist(p) and not unreal.EditorAssetLibrary.does_asset_exist(p):
            reg.scan_paths_synchronous([p], True)
            found = reg.get_assets_by_path(p, recursive=True) or []
            subdirs = [p] + [str(s) for s in (reg.get_sub_paths(p, True) or [])]
            folders.extend(d for d in subdirs if not _excluded(d, cfg) and d not in folders)
        else:
            obj_path = p if "." in p.rsplit("/", 1)[-1] else f"{p}.{p.rsplit('/', 1)[-1]}"
            data = unreal.EditorAssetLibrary.find_asset_data(obj_path)
            found = [data] if data and data.is_valid() else []
        for d in found:
            key = f"{d.package_name}.{d.asset_name}"
            if key in seen or _excluded(str(d.package_name), cfg):
                continue
            seen.add(key)
            assets.append(d)
    return assets, folders


def _rules_for(class_name: str, cfg: Config, rule_ids: Optional[set], on_save: bool):
    for r in all_rules():
        if rule_ids and r.id not in rule_ids:
            continue
        if on_save and not r.on_save:
            continue
        if not is_enabled(r, cfg):
            continue
        if class_name == REDIRECTOR:
            if REDIRECTOR in r.applies_to:
                yield r
            continue
        if r.applies(class_name):
            yield r


def check_context(ctx: AssetContext, result: ScanResult, rule_ids: Optional[set] = None, on_save: bool = False) -> None:
    for r in _rules_for(ctx.class_name, ctx.cfg, rule_ids, on_save):
        try:
            findings = normalize_findings(r.check_fn(ctx))
        except Exception:  # noqa: BLE001  单条规则失败不影响其他规则
            result.rule_errors.append({"rule_id": r.id, "asset": ctx.object_path, "error": traceback.format_exc()})
            _warn(f"规则 {r.id} 在 {ctx.object_path} 上执行失败（见报告 rule_errors）")
            continue
        for msg, data in findings:
            result.issues.append(Issue(r.id, effective_severity(r, ctx.cfg), r.category, ctx.object_path,
                                       ctx.class_name, msg, r.fix_mode, data))


def scan(paths: Iterable[str], cfg: Optional[Config] = None, rule_ids: Optional[Iterable[str]] = None,
         on_save: bool = False, show_progress: bool = True) -> ScanResult:
    from . import rules  # noqa: F401  确保规则已注册

    cfg = cfg or load_config()
    paths = list(paths)
    ids = set(rule_ids) if rule_ids else None
    result = ScanResult(paths, cfg)
    t0 = time.perf_counter()
    assets, folders = collect(paths, cfg)
    result.asset_count, result.folder_count = len(assets), len(folders)
    cache = ScanCache()
    total = len(assets) + len(folders)

    def _run(progress=None):
        for folder in folders:
            if progress and progress.should_cancel():
                result.cancelled = True
                return
            if progress:
                progress.enter_progress_frame(1, f"检查目录 {folder}")
            check_context(AssetContext(cfg, cache, folder=folder), result, ids, on_save)
        for data in assets:
            if progress and progress.should_cancel():
                result.cancelled = True
                return
            ctx = AssetContext(cfg, cache, asset_data=data)
            if progress:
                progress.enter_progress_frame(1, f"检查 {ctx.name}")
            check_context(ctx, result, ids, on_save)

    if show_progress and total > 0:
        with unreal.ScopedSlowTask(total, "ArtFlow 规范检查") as task:
            task.make_dialog(True)
            _run(task)
    else:
        _run()
    result.duration_s = time.perf_counter() - t0
    c = result.counts()
    _log(f"扫描完成：{result.asset_count} 个资产 / {result.folder_count} 个目录，"
         f"Error {c['error']} · Warning {c['warning']} · Info {c['info']}，耗时 {result.duration_s:.2f}s"
         + ("（已取消）" if result.cancelled else ""))
    return result


def check_asset_object(obj, cfg: Optional[Config] = None, on_save: bool = True) -> list[Issue]:
    """检查一个已加载的资产对象（Data Validation 用）。"""
    from . import rules  # noqa: F401

    cfg = cfg or load_config()
    data = unreal.EditorAssetLibrary.find_asset_data(obj.get_path_name())
    ctx = AssetContext(cfg, ScanCache(), asset_data=data)
    ctx._obj = obj
    result = ScanResult([ctx.object_path], cfg)
    check_context(ctx, result, on_save=on_save)
    return result.issues


# ======================================================================== 修复

def fix(issues: Iterable[Issue], cfg: Optional[Config] = None, dry_run: bool = True,
        allow_irreversible: bool = False, show_progress: bool = True) -> dict:
    """修复问题。返回 {applied, skipped, failed, transaction, log_file}。

    - dry_run=True：只列出会做什么，不改任何东西。
    - 可撤销修复在同一个事务里执行；不可撤销修复只有 allow_irreversible=True 才执行，并写日志。
    """
    from . import rules  # noqa: F401

    cfg = cfg or load_config()
    issues = [i if isinstance(i, Issue) else Issue.from_dict(i) for i in issues]
    undoable = [i for i in issues if i.fix_mode == "undoable"]
    irreversible = [i for i in issues if i.fix_mode == "irreversible"]
    report = {"dry_run": dry_run, "applied": [], "skipped": [], "failed": [], "transaction": None, "log_file": None,
              "non_transactional": []}

    for i in issues:
        if i.fix_mode is None:
            report["skipped"].append({"issue": i.key, "reason": "该规则不提供自动修复"})
    if not allow_irreversible:
        for i in irreversible:
            report["skipped"].append({"issue": i.key, "reason": "不可撤销的修复，需要显式允许（allow_irreversible=True）"})
        irreversible = []

    if dry_run:
        for i in undoable + irreversible:
            report["applied"].append({"issue": i.key, "action": f"[dry-run] 将修复：{i.message}",
                                      "fix_mode": i.fix_mode})
        return report

    cache = ScanCache()

    nontx_log: list = []

    def _apply(i: Issue, progress=None):
        r = get_rule(i.rule_id)
        if progress:
            progress.enter_progress_frame(1, f"修复 {i.rule_id} {classify.asset_name_of(i.asset)}")
        try:
            ctx = AssetContext.for_path(i.asset, cfg, cache)
            fix_mode = i.fix_mode
            if ctx.obj is not None:
                # Modify() 返回对象是否被记进事务。规则声明可撤销、但对象没有 RF_Transactional 时
                # （UE 5.8 用 Interchange 导入的贴图就是这样）Ctrl+Z 无效：不冒充可撤销，按不可撤销处理。
                recorded = bool(ctx.obj.modify())
                if fix_mode == "undoable" and not recorded:
                    if i.asset not in report["non_transactional"]:
                        report["non_transactional"].append(i.asset)
                    if not allow_irreversible:
                        report["skipped"].append({"issue": i.key, "reason": "资产不支持撤销（对象未标记 Transactional，"
                                                  "常见于 Interchange 导入的贴图），按不可撤销修复处理，需要显式允许"})
                        return
                    fix_mode = "irreversible"
            action = r.fix_fn(ctx, i)
            report["applied"].append({"issue": i.key, "action": action, "fix_mode": fix_mode})
            if fix_mode != i.fix_mode:
                nontx_log.append(report["applied"][-1])
        except Exception as exc:  # noqa: BLE001
            report["failed"].append({"issue": i.key, "error": f"{type(exc).__name__}: {exc}"})
            _warn(f"修复失败 {i.key}: {exc}")

    total = len(undoable) + len(irreversible)
    task = unreal.ScopedSlowTask(max(total, 1), "ArtFlow 规范修复") if show_progress else None
    if task:
        task.__enter__()
        task.make_dialog(True)
    try:
        if undoable:
            title = f"ArtFlow 规范修复（{len(undoable)} 项）"
            with unreal.ScopedEditorTransaction(title):
                for i in undoable:
                    _apply(i, task)
            if any(a["fix_mode"] == "undoable" for a in report["applied"]):
                report["transaction"] = title   # 全部落到不可撤销时事务为空，不能让调用方去撤销它
        if irreversible or nontx_log:
            log = list(nontx_log)
            for i in irreversible:
                before = len(report["applied"])
                _apply(i, task)
                if len(report["applied"]) > before:
                    log.append(report["applied"][-1])
            log_dir = saved_dir() / "FixLogs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / f"irreversible_{datetime.now():%Y%m%d_%H%M%S}.json"
            log_file.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
            report["log_file"] = str(log_file)
    finally:
        if task:
            task.__exit__(None, None, None)
    _log(f"修复完成：成功 {len(report['applied'])}，失败 {len(report['failed'])}，跳过 {len(report['skipped'])}"
         + (f"；可用 Ctrl+Z 撤销事务「{report['transaction']}」" if report["transaction"] else ""))
    return report

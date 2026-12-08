"""接入 UE Data Validation：保存资产 / 右键 Validate Assets 时自动跑 ArtFlow 规则。

原理：DataValidation 插件的 UEditorValidatorBase 把 K2_CanValidateAsset / K2_ValidateLoadedAsset 声明为
BlueprintNativeEvent，Python 子类可以重写；EditorValidatorSubsystem.AddValidator 是 BlueprintCallable，
启动时注册一个实例即可。保存时验证由 Project Settings → Data Validation → Validate On Save 控制（默认开）。

只跑 on_save=True 的规则（开销小的那批），并且只检查 scan.on_save_prefixes 下的资产。
"""

from __future__ import annotations

import unreal

from .config import cached_config

_VALIDATOR = None  # 保持 Python 引用，防止被 GC


@unreal.uclass()
class ArtFlowAssetValidator(unreal.EditorValidatorBase):
    """ArtFlow 资产规范检查（保存时运行开销小的规则）。"""

    @unreal.ufunction(override=True)
    def k2_can_validate_asset(self, asset):
        if asset is None:
            return False
        cfg = cached_config()
        prefixes = cfg.get("scan.on_save_prefixes") or ["/Game/ArtFlow"]
        excluded = cfg.get("scan.on_save_exclude_prefixes") or []
        path = asset.get_path_name()
        return path.startswith(tuple(prefixes)) and not (excluded and path.startswith(tuple(excluded)))

    @unreal.ufunction(override=True)
    def k2_validate_loaded_asset(self, asset):
        from .engine import check_asset_object

        try:
            issues = check_asset_object(asset, cfg=cached_config(), on_save=True)
        except Exception as exc:  # noqa: BLE001  验证器自身出错不能阻断保存流程
            self.asset_warning(asset, unreal.Text(f"[ArtFlow] 规范检查执行异常：{exc}"))
            self.asset_passes(asset)
            return unreal.DataValidationResult.VALID
        errors = [i for i in issues if i.severity == "error"]
        for i in issues:
            text = unreal.Text(f"[ArtFlow] {i.rule_id} {i.message}")
            if i.severity == "error":
                self.asset_fails(asset, text)
            elif i.severity == "warning":
                self.asset_warning(asset, text)
        if errors:
            return unreal.DataValidationResult.INVALID
        self.asset_passes(asset)
        return unreal.DataValidationResult.VALID


def register() -> bool:
    """注册到 EditorValidatorSubsystem。DataValidation 插件没启用时返回 False。"""
    global _VALIDATOR
    if not hasattr(unreal, "EditorValidatorSubsystem"):
        unreal.log_warning("[ArtFlow] DataValidation 插件未启用，保存时检查不可用")
        return False
    if _VALIDATOR is not None:
        return True
    subsystem = unreal.get_editor_subsystem(unreal.EditorValidatorSubsystem)
    validator = unreal.new_object(ArtFlowAssetValidator, outer=subsystem)
    subsystem.add_validator(validator)
    _VALIDATOR = validator
    unreal.log("[ArtFlow] 已注册 Data Validation 验证器（保存时检查 /Game/ArtFlow 下的资产）")
    return True


def validator_instance():
    return _VALIDATOR

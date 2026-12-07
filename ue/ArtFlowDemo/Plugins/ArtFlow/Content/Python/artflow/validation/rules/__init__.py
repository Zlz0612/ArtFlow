"""规则集合。导入本包即完成全部规则注册（每个模块里的 @rule 装饰器）。"""

from . import naming, directory, general, texture, mesh, material  # noqa: F401

MODULES = (naming, directory, general, texture, mesh, material)

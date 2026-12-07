# 第三方纯 Python 依赖（vendored）

UE 自带的 Python 里没有这些包。CLAUDE.md 规定不往引擎 Python 里 pip 装包，所以把纯 Python 源码随插件一起分发，用 `from artflow._vendor import yaml` 引用，不改引擎环境。

| 包 | 版本 | 许可 | 改动 |
|---|---|---|---|
| PyYAML | 6.0.4 | MIT（见 `yaml/LICENSE`） | 删除了 `cyaml.py`（依赖 C 扩展 `_yaml`，引擎里没有；`__init__.py` 本身会捕获 ImportError 回退到纯 Python 实现） |

升级方法：从 PyPI 下载对应版本的 sdist，把 `lib/yaml/*.py` 覆盖进来，再删掉 `cyaml.py`。

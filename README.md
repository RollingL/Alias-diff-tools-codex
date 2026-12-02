# Alias Model Diff

面向 Alias AutoStudio 2027.1 的离线 `.wire` 版本对比工具。计划检测新增、修改和删除，并在导出差异时保留模型结构树，供 Alias 和 VRED 2027.1 使用。

当前阶段为 **M0b API 探针**。在 Windows 11 部署机上解压探针 ZIP，双击 `run_probe.bat`，选择代表性的 `.wire` 文件。运行完毕后检查 VRED 导入并回传报告。详见 [部署机操作说明](docs/部署机操作说明.md)。

部署机的 OpenModel ABI 为 CPython 3.13 x64，Windows 探针按此构建。见 [开发方案](docs/开发方案.md)、[环境探针结论](docs/probe_report.md)和 [Alias API 核对清单](docs/api_notes.md)。在部署机验证 OpenModel 探针结果后，再进入正式提取和模型比较开发。

开发机测试命令为 `python3 -m unittest discover -s tests/unit -v`。macOS 需要 `pwsh`，Windows 使用系统自带的 Windows PowerShell。

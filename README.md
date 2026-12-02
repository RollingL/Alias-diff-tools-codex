# Alias Model Diff

面向 Alias AutoStudio 2027.1 的离线 `.wire` 版本对比工具。计划检测新增、修改和删除，并在导出差异时保留模型结构树，供 Alias 和 VRED 2027.1 使用。

当前交付是 **M0a 环境探针**。在 Windows 11 部署机上双击 `probe_00_env.bat`，把生成的 `probe_00_env_report.txt` 文本贴回开发会话。批处理和配套 PowerShell 脚本需要放在同一目录。详见 [部署机操作说明](docs/部署机操作说明.md)。

开发阶段见 [开发方案](docs/开发方案.md)，M0b 接口见 [Alias API 核对清单](docs/api_notes.md)。收到环境报告并确定 OpenModel 的 CPython ABI 后，才能选择 `amd_probe.exe` 的构建版本。在部署机验证 OpenModel 探针结果后，再进入正式提取和模型比较开发。

开发机测试命令为 `python3 -m unittest discover -s tests/unit -v`。macOS 需要 `pwsh`，Windows 使用系统自带的 Windows PowerShell。

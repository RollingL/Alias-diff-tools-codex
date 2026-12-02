# Alias OpenModel 环境探针结论

| 项目 | 部署机结论 |
| --- | --- |
| U0 | Windows 11 64 位。Alias 默认安装目录为 `C:\Program Files\Autodesk\AliasAutoStudio2027.1`，OpenModel 模块位于 `bin\alias_api_om.pyd`。 |
| U1（构建 ABI） | 模块为 x64，导入表引用 `python313.dll`，对应 CPython 3.13。Python DLL 位于 `bin\Python`。实际 DLL 加载与导入由 M0b 的 P01 验证。 |
| 实测内存 | 127.1 GiB。并行提取容量仍要等 P06 的峰值工作集结果。 |

M0b 的 OpenModel、真实模型与 VRED 检查等待部署机报告。

# 第三方组件与许可声明

vpc-ipam 的源代码以 **MIT License** 发布，详见 [LICENSE](LICENSE)。本文件说明项目在运行、打包与发布流程中使用的外部组件及其许可，便于再分发时保留必要声明。

## 运行与分发

| 组件 | 用途 | 许可 / 说明 |
|---|---|---|
| Python 3 标准库 | 后端运行时（`sqlite3`、`http.server`、`ipaddress`、`csv`、`json` 等） | [Python Software Foundation License](https://docs.python.org/3/license.html)（PSF-2.0） |
| SQLite | 单文件本地数据库引擎 | 公有领域（public domain） |

- **没有第三方 Python 包依赖**：不需要 `pip install`。
- **没有第三方前端库、字体或图标包**：页面与 SVG 图标均为项目自带代码/资源，不加载 CDN。
- 官方打包产物（macOS `.app` / Windows `.exe`）内嵌 Python 解释器与标准库，相应部分仍受 PSF-2.0 等原始许可约束；打包产物整体按 MIT 许可分发。

## 构建与打包（仅开发 / CI 使用，不进入源码许可）

| 组件 | 用途 | 许可 / 说明 |
|---|---|---|
| PyInstaller 6.22.3 | 在本地或 GitHub Actions 中打包 macOS / Windows 可执行文件 | GPL-2.0（含 bootloader 例外）。仅作为构建工具使用；其 bootloader 例外允许将打包产物按自选许可分发，不改变本项目源代码的 MIT 许可。 |

如果自行修改并再分发打包产物，请同时遵守 PyInstaller、Python 等组件的许可。

## GitHub Actions 工作流（不随产品分发）

`.github/workflows/build.yml` 使用以下 GitHub Actions：

- `actions/checkout@v4`
- `actions/setup-python@v5`
- `actions/setup-node@v4`
- `actions/upload-artifact@v4`
- `actions/download-artifact@v4`
- `softprops/action-gh-release@v2`

它们只在 GitHub Actions 运行环境中使用，不包含在源码或发布产物中；各 Action 的许可请以其仓库为准。

## 说明

本文件是便于理解的组件说明，不构成法律意见；如与各组件原始许可文本有出入，以原始许可文本为准。

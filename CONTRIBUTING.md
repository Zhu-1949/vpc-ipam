# 贡献指南

感谢你愿意改进 vpc-ipam。参与前请先阅读 [行为准则](CODE_OF_CONDUCT.md)；发现安全漏洞时请不要公开提交 Issue，请按 [SECURITY.md](SECURITY.md) 私下报告。

## 项目约定

- **零第三方运行时依赖**：后端只用 Python 标准库；前端是单文件 SPA，没有构建步骤。请不要引入 npm / pip 运行时依赖；如果确实有必要，请先开 Issue 讨论。
- **兼容 Python 3.8+**：不要使用只有更高版本才支持的语法或标准库接口。
- **数据格式与规则同步文档**：修改 API、数据库结构、体检规则或导入导出格式时，请同步更新 README 与 CHANGELOG。
- **禁止提交真实台账数据**：不要上传 `vpc_ipam.db`、数据库备份，以及包含真实 VPC 名称、云平台 VPC ID、IP、客户名称、内部域名的截图、日志或测试夹具。演示与测试数据必须使用合成数据（例如文档中的 `10.0.0.0/16` 示例网段）。
- 中文文案为主，请保持术语统一：VPC、子网、互联、CE/PE、静态路由、体检项。

## 本地开发

不需要安装依赖。克隆后直接运行：

```bash
git clone https://github.com/Zhu-1949/vpc-ipam.git
cd vpc-ipam
python3 app.py --port 8848
```

想用演示数据，请**指定独立的临时数据库路径**，避免碰到自己的真实台账：

```bash
VPC_IPAM_DB=/tmp/vpc-ipam-demo.db python3 app.py --port 8848 --reset
```

前端修改 `web/index.html` 后刷新浏览器即可生效；后端修改 `app.py` 后需要重启进程。

## 提交前检查

仓库自带两套不依赖第三方 Python 包的回归测试：

```bash
python3 -m py_compile app.py
python3 scripts/run_regression.py
node tests/ui-regression.cjs   # 需要 Node.js 18+，只用于校验前端脚本，不需要安装依赖
```

`scripts/run_regression.py` 会在系统临时目录生成合成旧库并验证迁移、导入导出与四格式导出接口；`tests/ui-regression.cjs` 会解析 `web/index.html` 的内联脚本并验证关键前端逻辑。涉及界面或拓扑交互的改动，请再用合成演示库在浏览器里手工确认一次，并在 PR 中说明验证方式。

## 提交与 Pull Request

1. 从 `main` 创建分支，一个 PR 聚焦一件事。
2. 提交信息建议使用 `fix:` / `feat:` / `docs:` / `test:` / `chore:` 前缀，简短说明改动原因。
3. 在 PR 描述里写清楚：改了什么、为什么要改、怎么验证的；涉及界面改动时附上**合成数据**截图。
4. 不要提交自动生成的 `dist/`、打包产物、数据库文件、编辑器临时文件或真实业务截图。
5. 维护者可能会请求补充测试或调整文案；请保持 PR 可审阅、可回滚。

## 发布流程（维护者）

打 `vX.Y.Z` 标签会触发 `.github/workflows/build.yml`，自动构建 macOS（arm64 / x64）与 Windows（x64）包、执行打包产物冒烟测试并发布 GitHub Release。普通代码与文档 PR 不会触发发布。

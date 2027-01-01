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

推荐用 Python 3.11 和 Node.js 20 运行下面的回归测试，不需要额外安装测试依赖：

```bash
python3 -m py_compile app.py
python3 -B scripts/run_regression.py
python3 -B -m unittest discover -s tests -p "test_*.py"
node --check web/export.js
node tests/ui-regression.cjs
node tests/export-regression.cjs
node --test tests/forms-regression.cjs tests/topology-regression.cjs
```

迁移回归只使用临时合成旧库。单元测试覆盖写入、路由、地址、导入、导出及发布逻辑。前端用例会加载页面真实脚本，但不能代替浏览器验收。界面或导出变更请再用独立演示库验证，检查图片能否解码、矢量文件能否解析，并在 PR 中说明验证方式和未覆盖的平台。

## 提交与 Pull Request

1. 从 `main` 创建分支，一个 PR 聚焦一件事。
2. 提交信息建议使用 `fix:` / `feat:` / `docs:` / `test:` / `chore:` 前缀，简短说明改动原因。
3. 在 PR 描述里写清楚：改了什么、为什么要改、怎么验证的；涉及界面改动时附上**合成数据**截图。
4. 不要提交自动生成的 `dist/`、打包产物、数据库文件、编辑器临时文件或真实业务截图。
5. 维护者可能会请求补充测试或调整文案；请保持 PR 可审阅、可回滚。

## 发布流程（维护者）

先更新 `VERSION`、`CHANGELOG.md`、README 与 `RELEASE_NOTES.md`，发布说明首行为 `# vpc-ipam vX.Y.Z`。推送同一版本的正式标签，或在 `main` 上手动执行 `build` 并填写 `release_tag`：构建固定到触发提交，源码测试和三端打包冒烟都通过后才创建 Release。手动留空只构建；已有标签若指向其他提交会中止，已有 Release 不会被替换。普通 PR 不会发布。

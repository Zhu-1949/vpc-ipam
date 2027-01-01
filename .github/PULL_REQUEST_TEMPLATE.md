## 改动说明

<!-- 为什么改、改了什么；关联 Issue 可写 Fixes #123 -->


## 验证方式

- [ ] `python3 -m py_compile app.py`
- [ ] `python3 scripts/run_regression.py`
- [ ] `node tests/ui-regression.cjs`
- [ ] 使用合成演示库在浏览器中手工验证（如有界面改动）

<!-- 界面改动请附合成数据截图；不要附真实台账或业务信息 -->

## 检查清单

- [ ] 未提交真实数据库、备份、真实 VPC / IP / 客户名称或业务截图
- [ ] 行为、API、数据模型或体检规则变化已同步更新 README 与 CHANGELOG
- [ ] 没有引入新的运行时第三方依赖（如确需引入，已在 Issue 中讨论）
- [ ] 改动范围聚焦，可回滚

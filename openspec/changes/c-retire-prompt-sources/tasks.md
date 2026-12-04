# 任务：退役 prompt-sources 只读来源端点（c-retire-prompt-sources）

- [x] 1.1 删除后端 `write/prompt_sources.py` 与 `main.py` 路由挂载
- [x] 1.2 删除端点测试；移除故事状态测试中依赖端点的第七来源/缺口用例
- [x] 1.3 删除前端 `.src-chips` 死样式；更新 chapter-dossier/plot-sim e2e 对旧端点与旧状态行的引用
- [x] 1.4 验证：后端 ruff＋全量 pytest；前端 tsc/build；`openspec validate --strict`

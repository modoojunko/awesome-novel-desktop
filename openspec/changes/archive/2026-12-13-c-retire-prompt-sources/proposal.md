# 提案：退役 prompt-sources 只读来源端点（c-retire-prompt-sources）

## Why

`c-retire-prose-aimodal`（#1134）删除 `AiAssistPanel` 与 `lib/promptSources.ts` 后，后端
`GET /api/novels/{project_id}/chapters/{chapter_ref}/prompt-sources` 不再有产品前端消费者。
保留端点会继续拖测试、打包面和后续维护，并让人误以为「提示词来源」页签仍存在。

## What Changes

- 删除 `client/backend/write/prompt_sources.py` 及 `main.py` 的路由挂载。
- 删除 `tests/test_prompt_sources_api.py`，移除 `test_story_state_consumption.py` 中依赖该端点的第七来源/缺口用例。
- 删除前端已无消费者的 `.src-chips` 样式与 e2e 中对旧「组装来源」端点/状态行的引用。
- 不动 `build_chapter_context`、故事状态块注入、章档/dossier 与生成链路的业务语义。

## Impact

- 后端：`write/prompt_sources.py`、`main.py`、两个测试文件。
- 前端：`design/book.css`、`e2e/chapter-dossier.spec.ts`、`e2e/plot-sim.spec.ts`。
- 行为零变化：被删端点已无渲染入口/调用方；故事状态仍由生成链注入并由后端测试覆盖。

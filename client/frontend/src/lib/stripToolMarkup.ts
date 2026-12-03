/** 思考卡显示净化：移除供应商原生工具调用标记，保留正常思考文字。
 *
 * 只作用于“思考过程”的展示层；模型原始思考、工具步卡参数、会话存档都不改。
 * 处理顺序：先删整段工具调用块，再兜底删残留标签，避免 `<tool_call>{...}</tool_call>`
 * 只掉标签留下裸 JSON。
 */

const TOOL_BLOCK = new RegExp(
  [
    "<tool_call>[\\s\\S]*?</tool_call>",
    "<[^>]*DSML[^>]*(?:tool_)?calls>[\\s\\S]*?</[^>]*DSML[^>]*(?:tool_)?calls>",
    "<[^>]*DSML[^>]*invoke[^>]*>[\\s\\S]*?</[^>]*DSML[^>]*invoke>",
    "<function\\s*=[^>]*>[\\s\\S]*?</function\\s*>",
  ].join("|"),
  "gi",
);

const TOOL_TAG =
  /<\/?[^>]*(?:DSML|tool_calls?|function\s*=|parameter\s*=|invoke\b)[^>]*>/gi;

export function stripToolMarkup(text: string): string {
  if (!text) return "";
  return text
    .replace(TOOL_BLOCK, "")
    .replace(TOOL_TAG, "")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

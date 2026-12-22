"""ask_user_question：需要作家本人拍板时，把选项收成一个会等待的问题。

工具本身不写库：executor 在 runtime 注入 ``runtime_ask_user_question`` 回调，
创建 durable question、把 run 停在等待点、用户回答后把答案作为 ToolResult 返回。
离线/测试调用没有 runtime 回调时明确失败，不假装问过用户。
"""

from __future__ import annotations

from assistant.tools import Tool, ToolContext, ToolResult


async def _ask_user_question(
    ctx: ToolContext,
    questions: list[dict],
) -> ToolResult:
    waiter = getattr(ctx, "runtime_ask_user_question", None)
    if waiter is None:
        return ToolResult(
            ok=False,
            summary="当前运行不能向用户提问（缺少 runtime 等待入口）。",
        )
    return await waiter({"questions": questions})


ASK_USER_QUESTION_TOOL = Tool(
    name="ask_user_question",
    kind="read",
    risk_level="low",
    description=(
        "需要作家本人选一个方向、偏好或取舍时调用：把候选收成一个选择框，"
        "停在输入框上方等作家回答；提交后本工具会返回答案，你再继续。"
        "适合「先选方向再出稿」「在 2-8 个候选里拍板」；能自己查到的资料、"
        "或不需要用户决定的事不要问。不要用多张产物卡代替一个问题；"
        "选项 label 要短，必要时写 description；可连续问 1-8 题，也可以让用户选其他。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "questions": {
                "type": "array",
                "description": "一次要向用户提问的 1-8 道题，按顺序展示",
                "minItems": 1,
                "maxItems": 8,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string",
                            "description": "本题稳定 id（同一批唯一；不填由系统生成）",
                        },
                        "header": {
                            "type": "string",
                            "description": "短标题（可选，如「主要看什么」）",
                        },
                        "question": {
                            "type": "string",
                            "description": "问题正文（给用户看的完整一句话）",
                        },
                        "detail": {
                            "type": "string",
                            "description": "补充说明（可选；不要堆长文）",
                        },
                        "multiple": {
                            "type": "boolean",
                            "description": "是否多选（默认单选）",
                        },
                        "allow_custom": {
                            "type": "boolean",
                            "description": "是否允许「其他」自由输入（默认 true）",
                        },
                        "options": {
                            "type": "array",
                            "description": "选项（0-8 个；0 个时仅自由输入）",
                            "maxItems": 8,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {
                                        "type": "string",
                                        "description": "选项短标签（给用户看）",
                                    },
                                    "description": {
                                        "type": "string",
                                        "description": "选项补充说明（可选）",
                                    },
                                    "recommended": {
                                        "type": "boolean",
                                        "description": "是否为推荐项（默认 false）",
                                    },
                                },
                                "required": ["label"],
                            },
                        },
                    },
                    "required": ["question"],
                },
            }
        },
        "required": ["questions"],
    },
    fn=_ask_user_question,
)

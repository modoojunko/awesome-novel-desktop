"""备份包格式契约头——FORMAT_VERSION 的唯一事实源。

演进规则（backup-restore spec）：加键=兼容不升版；删键/改布局=升版，读窗策略
按当次 change 裁定。character-settings-v2：角色段布局变化 → v2。
foreshadow-settings-v2：新增 hooks/hooks.yaml 伏笔段、settings 树摘除 hooks
键（删键+加段）→ v3。
卷纲换代（c-volume-view-storyline）：volumes 键集退役旧代字段 → v4；无用户
口径豁免 N-1 读窗——v0-v3 包可过版本门槛，但卷纲段旧键不承载（静默忽略）。
c-og-slim-v2：章档案删键（关键事件/地点/时间/叙事视角/视角指导/预期策略/
预期细节/可部分推进/段落规划/本章行动/场景卡/强度峰值·等级/情绪微弧线·钩子）
→ v6；同口径：v4 及更早包可过版本门槛，退役键按忽略处理（不落库、不报错）。
c-cover-avatar：新增 images/ 段（current 封面/头像 full/thumb + 书/角色图像设置）
与配置包 image_configs 段 → v7；v6 旧包无图像段时正常跳过。
c-knowledge-base：配置包新增 knowledge_base 段（账号 8 表；导入端跳过 tags、
恢复后重建标签索引）；单书包新增 kb/kb-book.yaml 书内 3 表 → v9；v8 旧包
缺段时正常跳过。
c-agent-runtime-sqlite：完整备份新增助手历史段（逐书 agent/assistant.yaml +
配置包 assistant 画像段）与 manifest backup_origin_id / has_assistant_records
→ v10；v9 及更早包无助手私密段，照旧导入且不触碰本机助手数据。
"""

FORMAT_VERSION = 10


# ── 产物归属单源（chapter-rewrite）─────────────────────────────────────────
# ref 语法双形制：主线 `vol-{N}-ch-{M}`；旧稿支线 `vol-{N}-ch-{M}-r{8hex}`。
# 一个产物文件名归属 ref R ⇔ 以 `{R}-` 开头，且**余段不构成旧稿后缀**
# （即余段不以 `r{8hex}-` 开头）——否则它属于更长的旧稿 ref。
import re as _re_refs

_GHOST_TAIL = _re_refs.compile(r"^r[0-9a-f]{8}-")


def belongs_to_ref(name: str, ref: str) -> bool:
    """产物归属判定（prompts/archives 共用）：边界感知，防主线吞旧稿产物。"""
    prefix = f"{ref}-"
    if not name.startswith(prefix):
        return False
    return not _GHOST_TAIL.match(name[len(prefix):])

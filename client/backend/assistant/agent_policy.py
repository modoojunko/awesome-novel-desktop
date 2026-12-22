"""工具策略矩阵与纯函数 PolicyEngine（c-agent-policy-approval 1.1 / 1.3）。

本模块是助手工具「能不能做」的统一策略源，与工具契约（入参/结果形状）分开：

* :class:`ToolSpec` —— 每个注册工具的 effect / feature / domain / risk /
  approval / human_only 等策略元数据；
* :class:`PolicyContext` —— 一次判定的调用上下文（用户、书、thread、run 启动
  时的档位/权益快照、书级 grants）；
* :class:`PolicyEngine` / :func:`evaluate_tool_policy` —— 规范化判定，结果
  只有 allow / deny / upgrade_required / approval_required / out_of_scope；
* :func:`validate_tool_policy_matrix` —— 启动时「注册表 × 策略表 × 页签域」
  双向对拍。缺声明、表外引用、重复冲突、缺 feature 的读工具、空 thread 可解析
  到域等错误都 fail loud。

口径：

* ``kind``（read/card/write）不参与「免策略」判断；读工具只要声明了 feature
  （如 ``read_prose_checks→human-taste``、``kb_read/kb_search_craft→
  kb-official``）就和其他工具走同一 feature 门禁；
* 空 / 非法 thread、未知工具、表外 ToolSpec 一律 deny（不默认放成全量）；
* approval=confirm 的写工具默认 approval_required；只有 run 启动快照的 tier
  是有效 MAX 且书级 grants 为 allow_book 才放行。存量 allow_all 读取语义按
  allow_book 处理（2.x 的存储/迁移不在此切片）；
* approval=hard_floor 或 human_only 的工具永远 approval_required
  （human_only=True），任何档位/授权都不会自动放行；
* 本切片不改旧 router / loop 的 gate，也不接入新 executor；executor 后续可直接
  调用 :func:`evaluate_tool_policy`。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from assistant import scopes


class ToolEffect(str, Enum):
    """工具效果分类（design：read/generate/write/internal/navigate）。"""

    READ = "read"
    GENERATE = "generate"
    WRITE = "write"
    INTERNAL = "internal"
    NAVIGATE = "navigate"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ApprovalLevel(str, Enum):
    """审批等级（design：never / confirm / hard_floor）。"""

    NEVER = "never"
    CONFIRM = "confirm"
    HARD_FLOOR = "hard_floor"


class PolicyOutcome(str, Enum):
    """PolicyEngine 的唯一结果集（规格命名）。"""

    ALLOW = "allow"
    DENY = "deny"
    UPGRADE_REQUIRED = "upgrade_required"
    APPROVAL_REQUIRED = "approval_required"
    OUT_OF_SCOPE = "out_of_scope"


# 两层授权档位（书级）；allow_all 是存量数据的读取别名，语义只等同 allow_book。
GRANT_CONFIRM_EACH = "confirm_each"
GRANT_ALLOW_BOOK = "allow_book"
GRANT_ALLOW_ALL = "allow_all"
KNOWN_GRANT_TIERS = frozenset({GRANT_CONFIRM_EACH, GRANT_ALLOW_BOOK, GRANT_ALLOW_ALL})

# allow_book 的「仅 MAX 成员」判定；tier 必须来自 run 启动快照，不能读当前设置。
MAX_TIERS = frozenset({"max", "lifetime"})

# 工具矩阵允许声明的 feature key（与 frontend/src/lib/features.ts 的 FeatureKey
# 全量登记对齐；含非 AI 权益 key，防「引用不存在 feature」误判合法 key）。
# 新 feature 未登记会在启动对拍时报「引用未知 feature」，不静默放行。
KNOWN_FEATURES = frozenset(
    {
        "tree-crud",
        "prose-edit",
        "version-history",
        "archive",
        "volume-chapter-config",
        "advanced-config-entry",
        "settings-7-items",
        "ai-plan",
        "ai-generate",
        "ai-plot",
        "ai-detect",
        "settings-ai-fields",
        "assistant-execute",
        "assistant-diverge",
        "outline-advanced-fields",
        "chapter-review",
        "prompt-panel",
        "ai-model",
        "kb-official",
        "human-taste",
        "image-generate",
        "deconstruct",
        "deconstruct-import",
    }
)

# 只对 MAX 档开放的特征（与旧 router 的 _MAX_ONLY 口径一致）。升级回执里的
# tier_required 由这里派生，不改变旧 router 自己的升级文案/判定。
MAX_ONLY_FEATURES = frozenset(
    {"human-taste", "image-generate", "assistant-diverge", "ai-plot", "deconstruct-import"}
)

# 产品口径要求必须带 feature 的读工具（1.4/1.6）。启动对拍按此断言，防止未来
# 把读类工具误声明成「无 feature」而重新走免档位旁路。
_REQUIRED_READ_FEATURES = {
    "read_prose_checks": "human-taste",
    "kb_search_craft": "kb-official",
    "kb_read": "kb-official",
}


def tier_required_for_feature(feature: str | None) -> str:
    """feature → 升级所需档位（只用于回执展示；授权与门禁仍由 features 判定）。"""
    return "max" if str(feature or "") in MAX_ONLY_FEATURES else "pro"


def hard_floor_tool_names(
    specs: Iterable[ToolSpec] | None = None,
) -> frozenset[str]:
    """已注册策略中必须人工确认（hard_floor / human_only）的工具名集合。

    旧 write_gate 的硬地板名单也由这里派生，不再维护一份可能引用不存在
    handler 的手写名字清单；未来 destructive 工具须进入 TOOL_SPECS 并标
    approval=hard_floor + human_only，启动对拍会要求它有真实 handler。
    """
    items = TOOL_SPECS if specs is None else specs
    return frozenset(
        spec.name
        for spec in items
        if spec.human_only or spec.approval is ApprovalLevel.HARD_FLOOR
    )


def _normalize_domain(value: Any) -> frozenset[str]:
    if isinstance(value, str):
        parts = [value]
    else:
        parts = list(value or ())
    return frozenset(str(part).strip() for part in parts if str(part or "").strip())


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def hash_tool_args(args: Mapping[str, Any] | None) -> str:
    """参数 canonical sha256；与 agent_approval_service.hash_args 同口径。

    不可 JSON 序列化时不抛（策略判定不因参数形状崩掉），返回空串交给上层
    契约校验处理。
    """
    try:
        return hashlib.sha256(_canonical_json(args or {}).encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        return ""


@dataclass(frozen=True)
class ToolSpec:
    """一个注册工具的**策略**元数据（与既有 ``assistant.tools.Tool`` 的入参
    schema 字段不是一件事，但二者必须被启动对拍锁定为同一份工具清单）。

    ``domain`` 为 ``{"shared"}`` 或页签 thread scope 键集合（``{"set:"}``、
    ``{"ch:og", "vol"}`` …）。域由页签 thread 派生；空/非法 thread 在
    PolicyEngine 中 deny，不落到共享全量。
    """

    name: str
    effect: ToolEffect
    feature: str | None
    domain: frozenset[str] | str | Sequence[str]
    risk: RiskLevel
    approval: ApprovalLevel
    human_only: bool = False
    # 执行类工具必须具备 assistant-execute（与既有 Tool.requires_feature 对拍）。
    requires_execute: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "effect", ToolEffect(self.effect))
        object.__setattr__(self, "risk", RiskLevel(self.risk))
        object.__setattr__(self, "approval", ApprovalLevel(self.approval))
        feature = str(self.feature or "").strip()
        object.__setattr__(self, "feature", feature or None)
        object.__setattr__(self, "domain", _normalize_domain(self.domain))

    @property
    def feature_key(self) -> str:
        """兼容既有命名：空 feature 用空串（策略表内部用 None 表示可空）。"""
        return self.feature or ""

    def required_features(self) -> tuple[str, ...]:
        """按判定顺序列出所需 feature：执行键先于业务 feature（1.6 口径）。"""
        out: list[str] = []
        if self.requires_execute:
            out.append("assistant-execute")
        if self.feature and self.feature not in out:
            out.append(self.feature)
        return tuple(out)

    def policy_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "effect": self.effect.value,
            "feature": self.feature,
            "domain": sorted(self.domain),
            "risk": self.risk.value,
            "approval": self.approval.value,
            "human_only": bool(self.human_only),
            "requires_execute": bool(self.requires_execute),
        }

    @property
    def tool_policy_hash(self) -> str:
        """工具策略元数据 canonical hash（供 2.4 审批绑定/superseded 使用）。"""
        return hashlib.sha256(_canonical_json(self.policy_dict()).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BookGrants:
    """书级授权档位的最小读取形状（2.1 的存储/迁移不在本切片）。"""

    tier: str = GRANT_CONFIRM_EACH

    def effective_tier(self) -> str:
        """allow_all 读取等同 allow_book；未知/缺失回落最严格的 confirm_each。"""
        raw = str(self.tier or "").strip()
        if raw == GRANT_ALLOW_ALL:
            return GRANT_ALLOW_BOOK
        if raw in (GRANT_CONFIRM_EACH, GRANT_ALLOW_BOOK):
            return raw
        return GRANT_CONFIRM_EACH


def _coerce_grants(value: Any) -> BookGrants:
    if isinstance(value, BookGrants):
        return value
    if isinstance(value, str):
        return BookGrants(value)
    if isinstance(value, Mapping):
        return BookGrants(str(value.get("tier") or GRANT_CONFIRM_EACH))
    return BookGrants()


@dataclass(frozen=True)
class PolicyContext:
    """一次策略判定的上下文（应为 run 启动时捕获的快照）。

    ``tier`` 是有效档位（过期/非会员须由调用方落成 free/none），只用于
    allow_book 的「仅 MAX」判定；``features`` 是同一快照的权益集合，feature
    门禁只看它，不读当前全局设置（运行中切档不影响本 run）。
    """

    user_id: str
    novel_id: str
    thread: str
    tier: str = "free"
    features: frozenset[str] | Sequence[str] = frozenset()
    grants: BookGrants | Mapping[str, Any] | str = field(default_factory=BookGrants)
    run_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "features", frozenset(self.features or ()))


def policy_context_from_snapshot(
    *,
    user_id: str,
    novel_id: str,
    thread: str,
    run_id: str = "",
    snapshot: Mapping[str, Any] | None = None,
) -> PolicyContext:
    """run.policy_snapshot_json → PolicyContext（缺字段一律 fail-closed）。

    快照形状由 ``agent_policy_snapshot.capture_policy_snapshot`` 写入：
    ``{"tier", "features", "grants": {"tier": ...}, "is_member"}``。缺失/形状
    不对时按 tier=free、features=空、grants=confirm_each 处理；不会读当前
    全局权益或当前书级 grant（运行中切档/切授权不影响本 run）。
    """
    snap = snapshot if isinstance(snapshot, Mapping) else {}
    raw_features = snap.get("features")
    if isinstance(raw_features, (list, tuple, set, frozenset)):
        features = frozenset(
            str(item).strip() for item in raw_features if str(item or "").strip()
        )
    else:
        features = frozenset()
    tier_raw = snap.get("tier")
    tier = str(tier_raw).strip() if isinstance(tier_raw, str) and tier_raw.strip() else "free"
    if snap.get("is_member") is not True:
        # 非会员/缺失 is_member 时，即使快照残留 max/features 也不得自动放行
        # （与 check_permission 的过期/注销语义对齐；缺失字段 fail-closed）。
        tier = "free"
        features = frozenset()
    grants_raw = snap.get("grants")
    if isinstance(grants_raw, (Mapping, str)):
        grants: BookGrants | Mapping[str, Any] | str = grants_raw
    else:
        grants = BookGrants()
    return PolicyContext(
        user_id=user_id,
        novel_id=novel_id,
        thread=thread,
        tier=tier,
        features=features,
        grants=grants,
        run_id=run_id,
    )


@dataclass(frozen=True)
class PolicyDecision:
    """PolicyEngine.evaluate 的结果；所有入口只认 ``outcome``。"""

    outcome: PolicyOutcome
    tool: str
    reason: str = ""
    effect: ToolEffect | None = None
    # 升级时为第一个缺失 feature；其余情况为工具声明的业务 feature（可空）。
    feature: str | None = None
    required_features: tuple[str, ...] = ()
    missing_features: tuple[str, ...] = ()
    tier_required: str | None = None
    approval: ApprovalLevel = ApprovalLevel.NEVER
    human_only: bool = False
    domain: frozenset[str] = frozenset()
    args_hash: str = ""

    @property
    def allowed(self) -> bool:
        return self.outcome is PolicyOutcome.ALLOW

    @property
    def needs_approval(self) -> bool:
        return self.outcome is PolicyOutcome.APPROVAL_REQUIRED

    @property
    def upgrade_required(self) -> bool:
        return self.outcome is PolicyOutcome.UPGRADE_REQUIRED

    @property
    def out_of_scope(self) -> bool:
        return self.outcome is PolicyOutcome.OUT_OF_SCOPE


# 兼容别名：调用方/评审可能用 PolicyResult / ApprovalMode 命名。
PolicyResult = PolicyDecision
ApprovalMode = ApprovalLevel


def _make_decision(
    spec: ToolSpec | None,
    name: str,
    outcome: PolicyOutcome,
    reason: str,
    args_hash: str,
    **overrides: Any,
) -> PolicyDecision:
    fields: dict[str, Any] = {
        "outcome": outcome,
        "tool": name,
        "reason": reason,
        "effect": spec.effect if spec is not None else None,
        "feature": spec.feature if spec is not None else None,
        "required_features": spec.required_features() if spec is not None else (),
        "approval": spec.approval if spec is not None else ApprovalLevel.NEVER,
        "human_only": spec.human_only if spec is not None else False,
        "domain": spec.domain if spec is not None else frozenset(),
        "args_hash": args_hash,
    }
    fields.update(overrides)
    return PolicyDecision(**fields)


class PolicyEngine:
    """纯函数策略引擎：不碰 DB、不调全局权限、不发事件。

    ``specs`` 默认是完整策略表；单测/未来场景可注入同一形状的自定义策略，
    但 ``evaluate`` 只接受**该引擎已登记**的 ToolSpec，表外对象仍 fail-closed。
    """

    def __init__(self, specs: Iterable[ToolSpec] | Mapping[str, ToolSpec] | None = None):
        self._specs = build_tool_spec_map(TOOL_SPECS if specs is None else specs)

    @property
    def specs(self) -> Mapping[str, ToolSpec]:
        return self._specs

    def evaluate(
        self,
        ctx: PolicyContext,
        tool: str | ToolSpec,
        args: Mapping[str, Any] | None = None,
    ) -> PolicyDecision:
        """评估一个工具调用；args 预留参数级策略并纳入 canonical 绑定 hash。

        判定顺序：工具/上下文/thread 合法性 → 页签域 → feature/执行键 →
        approval（hard_floor → confirm/grants）。任何一步不满足都 fail-closed，
        不会回落到「允许」。
        """
        args_hash = hash_tool_args(args)
        raw_name = tool.name if isinstance(tool, ToolSpec) else tool
        name = str(raw_name or "").strip()
        spec = self._specs.get(name)
        if spec is None:
            return _make_decision(
                None, name, PolicyOutcome.DENY, "unknown_tool", args_hash
            )
        if isinstance(tool, ToolSpec) and tool != spec:
            # 不能拿一个自造的 ToolSpec 绕过策略表。
            return _make_decision(
                spec, name, PolicyOutcome.DENY, "policy_spec_mismatch", args_hash
            )
        if ctx is None or not isinstance(ctx, PolicyContext):
            return _make_decision(
                spec, name, PolicyOutcome.DENY, "invalid_context", args_hash
            )
        if not str(ctx.user_id or "").strip() or not str(ctx.novel_id or "").strip():
            return _make_decision(
                spec, name, PolicyOutcome.DENY, "invalid_context", args_hash
            )
        thread = str(ctx.thread or "").strip()
        scope_key = scopes.scope_key_of_thread(thread)
        if not thread or scope_key is None:
            return _make_decision(
                spec, name, PolicyOutcome.DENY, "invalid_thread", args_hash
            )
        if "shared" not in spec.domain and scope_key not in spec.domain:
            return _make_decision(
                spec, name, PolicyOutcome.OUT_OF_SCOPE, "out_of_scope", args_hash
            )

        features = frozenset(str(f).strip() for f in (ctx.features or ()) if str(f).strip())
        required = spec.required_features()
        missing = tuple(f for f in required if f not in features)
        if missing:
            return _make_decision(
                spec,
                name,
                PolicyOutcome.UPGRADE_REQUIRED,
                "missing_feature",
                args_hash,
                feature=missing[0],
                missing_features=missing,
                tier_required=tier_required_for_feature(missing[0]),
            )

        if spec.human_only or spec.approval is ApprovalLevel.HARD_FLOOR:
            return _make_decision(
                spec,
                name,
                PolicyOutcome.APPROVAL_REQUIRED,
                "hard_floor",
                args_hash,
                human_only=True,
            )
        if spec.approval is ApprovalLevel.CONFIRM:
            grants = _coerce_grants(ctx.grants)
            if (
                grants.effective_tier() == GRANT_ALLOW_BOOK
                and str(ctx.tier or "").strip() in MAX_TIERS
            ):
                return _make_decision(
                    spec, name, PolicyOutcome.ALLOW, "allowed_by_book_grant", args_hash
                )
            return _make_decision(
                spec,
                name,
                PolicyOutcome.APPROVAL_REQUIRED,
                "confirmation_required",
                args_hash,
            )
        # 写效果却声明 approval=never 是自相矛盾的策略，运行时也拒绝（启动校验
        # 本应更早拦下）。
        if spec.effect is ToolEffect.WRITE:
            return _make_decision(
                spec, name, PolicyOutcome.DENY, "invalid_tool_policy", args_hash
            )
        return _make_decision(spec, name, PolicyOutcome.ALLOW, "allowed", args_hash)


def build_tool_spec_map(
    specs: Iterable[ToolSpec] | Mapping[str, ToolSpec],
) -> dict[str, ToolSpec]:
    """把策略声明索成 name→ToolSpec；重复/键名不一致直接 ValueError（fail loud）。"""
    out: dict[str, ToolSpec] = {}
    if isinstance(specs, Mapping):
        items = list(specs.items())
        for key, spec in items:
            if not isinstance(spec, ToolSpec):
                raise TypeError(f"策略表值必须是 ToolSpec：{key!r}")
            if str(key) != spec.name:
                raise ValueError(f"策略表键名与 ToolSpec.name 不一致：{key!r} != {spec.name!r}")
            if spec.name in out:
                raise ValueError(f"策略表重复声明：{spec.name}")
            out[spec.name] = spec
        return out
    for spec in specs:
        if not isinstance(spec, ToolSpec):
            raise TypeError(f"策略表必须是 ToolSpec：{spec!r}")
        if spec.name in out:
            raise ValueError(f"策略表重复声明：{spec.name}")
        out[spec.name] = spec
    return out


# ── 策略矩阵（注册表 66 工具逐项映射；启动对拍/单测锁定 100% 覆盖）────────────

TOOL_SPECS: tuple[ToolSpec, ...] = (
    # 共享读（跨页签）
    ToolSpec("read_chapter", "read", None, "shared", "low", "never"),
    ToolSpec("read_prose_checks", "read", "human-taste", ("ch:prose",), "low", "never"),
    ToolSpec("read_outline", "read", None, "shared", "low", "never"),
    ToolSpec("read_settings", "read", None, "shared", "low", "never"),
    ToolSpec("read_story_state", "read", None, "shared", "low", "never"),
    ToolSpec("read_progress", "read", None, "shared", "low", "never"),
    ToolSpec("read_write_prompt", "read", None, "shared", "low", "never"),
    ToolSpec("ask_user_question", "read", None, "shared", "low", "never"),
    # 卷纲域
    ToolSpec("write_volume_fields", "write", "ai-plan", ("vol",), "high", "confirm", requires_execute=True),
    ToolSpec("draft_volume_plan", "generate", "ai-plan", ("vol",), "high", "never"),
    ToolSpec("draft_volume_expand", "generate", "ai-plan", ("vol",), "high", "never"),
    # 章纲 / 跨章纲卷
    ToolSpec("draft_chapter_split", "generate", "ai-plan", ("ch:og", "vol"), "high", "never"),
    ToolSpec("draft_chapter_plot", "generate", "ai-plan", ("ch:og",), "high", "never"),
    ToolSpec("draft_arc", "generate", "settings-ai-fields", ("set:", "vol"), "high", "never"),
    ToolSpec(
        "check_consistency",
        "generate",
        "ai-plan",
        ("ch:og", "set:", "ch:settings", "ch:relations", "ch:hooks", "vol"),
        "high",
        "never",
    ),
    ToolSpec("draft_names", "generate", "ai-plan", ("ch:og", "set:", "vol"), "high", "never"),
    ToolSpec("diverge_character_group", "generate", "assistant-diverge", ("set:", "vol"), "high", "never"),
    ToolSpec("diverge_plot_branches", "generate", "assistant-diverge", ("vol",), "high", "never"),
    ToolSpec("draft_prose_plan", "generate", "ai-generate", ("ch:prose",), "high", "never"),
    # 画像 / 知识库 / 记忆 / 计划（内部状态或共享读）
    ToolSpec("profile_read", "read", None, "shared", "low", "never"),
    ToolSpec("profile_update", "internal", None, "shared", "high", "never"),
    ToolSpec("kb_search", "read", None, "shared", "high", "never"),
    # kb_read 注册表旧 feature_key 为空，但新策略矩阵按官方层 kb-official 门禁
    # （1.4 才接旧 router；本切片不改旧行为，仅把正确策略声明出来）。
    ToolSpec("kb_read", "read", "kb-official", "shared", "high", "never"),
    ToolSpec("kb_create_entry", "write", "ai-plan", ("set:",), "high", "confirm", requires_execute=True),
    ToolSpec("kb_update_entry", "write", "ai-plan", ("set:",), "high", "confirm", requires_execute=True),
    ToolSpec("kb_search_craft", "read", "kb-official", "shared", "low", "never"),
    ToolSpec("draft_character", "generate", "settings-ai-fields", "shared", "low", "never"),
    ToolSpec(
        "settings_character_bootstrap",
        "generate",
        "settings-ai-fields",
        ("set:",),
        "high",
        "never",
    ),
    ToolSpec("write_style_fields", "write", None, ("set:",), "high", "confirm", requires_execute=True),
    ToolSpec("write_story_arc", "write", None, ("set:",), "high", "confirm", requires_execute=True),
    ToolSpec("write_character_fields", "write", None, ("set:",), "high", "confirm", requires_execute=True),
    # 设定域
    ToolSpec("settings_og_fill", "generate", "settings-ai-fields", ("ch:og",), "low", "never"),
    ToolSpec("read_page_fields", "read", None, ("set:",), "high", "never"),
    ToolSpec("read_page_schema", "read", None, ("ch:og", "set:", "vol"), "high", "never"),
    ToolSpec("read_genre_catalog", "read", None, ("set:",), "high", "never"),
    ToolSpec("settings_genre_pick", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("settings_genre_core_promise", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("settings_genre_forbidden_list", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("settings_genre_cost_ratio", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("settings_genre_battlefield", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec(
        "settings_hooks_draft",
        "generate",
        "settings-ai-fields",
        ("ch:hooks", "set:"),
        "high",
        "never",
    ),
    ToolSpec(
        "settings_hooks_check",
        "generate",
        "settings-ai-fields",
        ("ch:hooks", "set:"),
        "high",
        "never",
    ),
    ToolSpec(
        "hooks_payoff",
        "generate",
        "settings-ai-fields",
        ("ch:hooks", "set:"),
        "high",
        "never",
    ),
    ToolSpec(
        "hooks_check_one",
        "generate",
        "settings-ai-fields",
        ("ch:hooks", "set:"),
        "high",
        "never",
    ),
    ToolSpec("settings_intro", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("draft_style", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("simulate_plot", "generate", "ai-plot", ("ch:og",), "high", "never"),
    ToolSpec("draw_plot_cards", "generate", "ai-plan", ("ch:og",), "high", "never"),
    ToolSpec("review_cast", "generate", "ai-plan", ("ch:og",), "high", "never"),
    ToolSpec("read_chapter_versions", "read", None, "shared", "low", "never"),
    ToolSpec("read_book_structure", "read", None, "shared", "low", "never"),
    # UI / 页面操作（effect=navigate；域内导航工具不放共享全量）
    ToolSpec(
        "switch_tab",
        "navigate",
        None,
        ("ch:og", "ch:prose", "ch:settings", "ch:relations", "ch:hooks", "ch:actions"),
        "low",
        "never",
    ),
    ToolSpec("navigate", "navigate", None, "shared", "low", "never"),
    ToolSpec("point_page_field", "navigate", None, ("ch:og", "set:", "vol"), "low", "never"),
    # 结构管理写（共享域）：confirm/unconfirm/unarchive 已接同事务 effect 写链；
    # archive_chapter / add_volume / add_chapter 无幂等 undo adapter，标 hard_floor
    # （任何 allow_book/MAX/既有批准都不能跳过人工确认）。
    ToolSpec("confirm_chapter", "write", None, "shared", "high", "confirm", requires_execute=True),
    ToolSpec("unconfirm_chapter", "write", None, "shared", "high", "confirm", requires_execute=True),
    ToolSpec(
        "archive_chapter",
        "write",
        None,
        "shared",
        "high",
        "hard_floor",
        human_only=True,
        requires_execute=True,
    ),
    ToolSpec("unarchive_chapter", "write", None, "shared", "high", "confirm", requires_execute=True),
    ToolSpec(
        "add_volume",
        "write",
        None,
        "shared",
        "high",
        "hard_floor",
        human_only=True,
        requires_execute=True,
    ),
    ToolSpec(
        "add_chapter",
        "write",
        None,
        "shared",
        "high",
        "hard_floor",
        human_only=True,
        requires_execute=True,
    ),
    ToolSpec("draft_worldbuilding", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("check_worldbuilding", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    ToolSpec("lore_suggest", "generate", "settings-ai-fields", ("set:",), "high", "never"),
    # 书级记忆（内部状态写，不弹授权卡——沿用现状）
    ToolSpec("recall_book_memory", "read", None, "shared", "low", "never"),
    ToolSpec("remember_book_memory", "internal", None, "shared", "high", "never"),
    ToolSpec("forget_book_memory", "internal", None, "shared", "high", "never"),
    ToolSpec("remember_decision", "internal", None, "shared", "high", "never"),
    ToolSpec("recall_decisions", "read", None, "shared", "low", "never"),
    ToolSpec("update_plan", "internal", None, "shared", "low", "never"),
    # 字段级页面写（无 feature，仍须 assistant-execute + confirm）
    ToolSpec("write_chapter_fields", "write", None, ("ch:og",), "high", "confirm", requires_execute=True),
    ToolSpec("write_settings_field", "write", None, ("set:",), "high", "confirm", requires_execute=True),
)

DEFAULT_POLICY_ENGINE = PolicyEngine(TOOL_SPECS)


def evaluate_tool_policy(
    ctx: PolicyContext,
    tool: str | ToolSpec,
    args: Mapping[str, Any] | None = None,
    *,
    engine: PolicyEngine | None = None,
) -> PolicyDecision:
    """通用的 PolicyEngine 入口（executor 后续在 gate 前调用）。

    ``decision = evaluate_tool_policy(ctx, tool_name, args)``；按
    ``decision.outcome`` 分派 allow / deny / upgrade_required /
    approval_required / out_of_scope。默认使用全量策略表；可用 ``engine=`` 注入
    自定义引擎（仅测试/未来场景）。
    """
    return (engine or DEFAULT_POLICY_ENGINE).evaluate(ctx, tool, args)


# ── 启动双向对拍（1.3）────────────────────────────────────────────────────


def _validate_spec_fields(spec: ToolSpec) -> list[str]:
    errs: list[str] = []
    name = spec.name or "<unnamed>"
    if not isinstance(spec.name, str) or not spec.name.strip():
        errs.append("策略表存在空工具名")
    if not isinstance(spec.effect, ToolEffect):
        errs.append(f"{name}: effect 非法的 {spec.effect!r}")
    if not isinstance(spec.risk, RiskLevel):
        errs.append(f"{name}: risk 非法 {spec.risk!r}")
    if not isinstance(spec.approval, ApprovalLevel):
        errs.append(f"{name}: approval 非法 {spec.approval!r}")
    if not spec.domain:
        errs.append(f"{name}: domain 为空（必须 shared 或页签域）")
    else:
        known_domains = {"shared", *scopes.known_scope_keys()}
        unknown = sorted(set(spec.domain) - known_domains)
        if unknown:
            errs.append(f"{name}: 引用不存在的域 {unknown}")
        if "shared" in spec.domain and len(spec.domain) != 1:
            errs.append(f"{name}: domain 不能把 shared 与其他域混用")
    if spec.feature is not None and spec.feature not in KNOWN_FEATURES:
        errs.append(f"{name}: 引用不存在的 feature {spec.feature!r}")
    if spec.human_only != (spec.approval is ApprovalLevel.HARD_FLOOR):
        errs.append(f"{name}: human_only 与 approval=hard_floor 不一致")
    if spec.effect is ToolEffect.WRITE:
        if spec.approval is ApprovalLevel.NEVER:
            errs.append(f"{name}: 写工具不得声明 approval=never")
        if not spec.requires_execute:
            errs.append(f"{name}: 写工具缺少 assistant-execute 执行键声明")
    elif spec.requires_execute:
        errs.append(f"{name}: 非 write 工具不应要求 assistant-execute")
    return errs


def _validate_against_tool(tool: Any, spec: ToolSpec) -> list[str]:
    errs: list[str] = []
    name = spec.name
    kind = str(getattr(tool, "kind", "") or "")
    if getattr(tool, "fn", None) is None:
        errs.append(f"{name}: 工具缺少可执行 handler（fn is None）")
    if kind == "write" and spec.effect is not ToolEffect.WRITE:
        errs.append(f"{name}: kind=write 但 effect={spec.effect.value}")
    elif kind == "card" and spec.effect is not ToolEffect.GENERATE:
        errs.append(f"{name}: kind=card 但 effect={spec.effect.value}")
    elif kind == "read" and spec.effect not in (
        ToolEffect.READ,
        ToolEffect.INTERNAL,
        ToolEffect.NAVIGATE,
    ):
        errs.append(f"{name}: kind=read 但 effect={spec.effect.value}")
    elif kind not in ("read", "card", "write"):
        errs.append(f"{name}: 未知 kind {kind!r}")

    req_execute = str(getattr(tool, "requires_feature", "") or "").strip()
    tool_requires_execute = req_execute == "assistant-execute"
    if req_execute and not tool_requires_execute:
        errs.append(f"{name}: 注册表 requires_feature 非法 {req_execute!r}")
    if kind == "write" and not tool_requires_execute:
        errs.append(f"{name}: 执行类工具缺 requires_feature=assistant-execute")
    if kind != "write" and tool_requires_execute:
        errs.append(f"{name}: 读类/产卡类工具不得声明 assistant-execute")
    if spec.requires_execute != tool_requires_execute:
        errs.append(
            f"{name}: 策略 requires_execute={spec.requires_execute} 与注册表 "
            f"requires_feature={req_execute or None!r} 不一致"
        )

    tool_feature = str(getattr(tool, "feature_key", "") or "").strip()
    spec_feature = spec.feature or ""
    if tool_feature and spec_feature != tool_feature:
        errs.append(
            f"{name}: 读/产卡工具 feature_key={tool_feature!r} 与策略 "
            f"feature={spec.feature!r} 不一致（读类不得被声明成无 feature）"
        )
    if kind != "read" and not tool_feature and spec_feature:
        errs.append(
            f"{name}: 非读工具策略声明了注册表未声明的 feature={spec_feature!r}"
        )
    return errs


def _scope_error(name: str, spec: ToolSpec) -> list[str]:
    """策略 domain 必须与页签 scopes 声明完全一致（双向）。"""
    if name in scopes.shared_tool_names():
        expected = frozenset({"shared"})
    else:
        expected = frozenset(
            key
            for key in scopes.known_scope_keys()
            if name in scopes.tools_for_scope(key)
        )
    if spec.domain != expected:
        return [
            (
                f"{name}: 策略 domain={sorted(spec.domain)} 与页签域映射 "
                f"{sorted(expected)} 不一致"
            )
        ]
    return []


def validate_tool_policy_matrix(
    registry: Iterable[Any] | None = None,
    specs: Iterable[ToolSpec] | Mapping[str, ToolSpec] | None = None,
) -> list[str]:
    """启动双向对拍：注册表 ↔ 策略表 ↔ 页签域；返回错误列表（空＝通过）。

    参数可注入用于测试「配置错误」路径；默认使用真实 TOOL_REGISTRY /
    TOOL_SPECS。调用方（main lifespan）在返回非空时 raise RuntimeError 阻止加载。
    """
    if registry is None:
        from assistant.tools import TOOL_REGISTRY

        registry = TOOL_REGISTRY
    if specs is None:
        specs = TOOL_SPECS

    registry_list = list(registry)
    errs: list[str] = []

    if isinstance(specs, Mapping):
        spec_list: list[ToolSpec] = []
        for key, spec in specs.items():
            if not isinstance(spec, ToolSpec):
                errs.append(f"策略表值必须是 ToolSpec：{key!r}")
                continue
            if str(key) != spec.name:
                errs.append(f"策略表键名与 ToolSpec.name 不一致：{key!r} != {spec.name!r}")
                continue
            spec_list.append(spec)
    else:
        spec_list = list(specs)

    reg_names = [str(getattr(t, "name", "") or "") for t in registry_list]
    spec_names = [str(getattr(s, "name", "") or "") for s in spec_list]
    reg_dupes = sorted({n for n in reg_names if reg_names.count(n) > 1})
    spec_dupes = sorted({n for n in spec_names if spec_names.count(n) > 1})
    if reg_dupes:
        errs.append(f"工具注册表重复声明：{reg_dupes}")
    if spec_dupes:
        errs.append(f"策略表重复声明：{spec_dupes}")

    reg_by_name = {name: tool for name, tool in zip(reg_names, registry_list)}
    spec_by_name: dict[str, ToolSpec] = {}
    for name, spec in zip(spec_names, spec_list):
        if not isinstance(spec, ToolSpec):
            errs.append(f"策略表包含非 ToolSpec：{name!r}")
            continue
        spec_by_name.setdefault(name, spec)

    missing = sorted(set(reg_names) - set(spec_names))
    extra = sorted(set(spec_names) - set(reg_names))
    if missing:
        errs.append(f"工具策略表缺少声明（未声明，fail-closed）：{missing}")
    if extra:
        errs.append(f"策略表引用了注册表外的工具：{extra}")

    for name in sorted(set(reg_names) & set(spec_names)):
        spec = spec_by_name.get(name)
        tool = reg_by_name.get(name)
        if spec is None or tool is None:
            continue
        errs.extend(_validate_spec_fields(spec))
        errs.extend(_validate_against_tool(tool, spec))
        errs.extend(_scope_error(name, spec))

    for name, feature in _REQUIRED_READ_FEATURES.items():
        spec = spec_by_name.get(name)
        if spec is not None and spec.feature != feature:
            errs.append(
                f"{name}: 带 feature 的读工具不得声明成无 feature；"
                f"矩阵必须声明 feature={feature!r}（当前 {spec.feature!r}）"
            )

    # 空/非法 thread 必须解析失败：任何前缀匹配到域都说明策略层会误开工具。
    if scopes.scope_key_of_thread("") is not None:
        errs.append("空 thread 解析到了域：必须 fail-closed（不可放开全量工具）")
    for probe in ("   ", "__no_such_scope__"):
        if scopes.scope_key_of_thread(probe) is not None:
            errs.append(f"非法 thread {probe!r} 解析到了域：必须 fail-closed")
    return errs


__all__ = [
    "DEFAULT_POLICY_ENGINE",
    "GRANT_ALLOW_ALL",
    "GRANT_ALLOW_BOOK",
    "GRANT_CONFIRM_EACH",
    "KNOWN_FEATURES",
    "KNOWN_GRANT_TIERS",
    "MAX_ONLY_FEATURES",
    "MAX_TIERS",
    "TOOL_SPECS",
    "ApprovalLevel",
    "ApprovalMode",
    "BookGrants",
    "PolicyContext",
    "PolicyDecision",
    "PolicyEngine",
    "PolicyOutcome",
    "PolicyResult",
    "RiskLevel",
    "ToolEffect",
    "ToolSpec",
    "build_tool_spec_map",
    "evaluate_tool_policy",
    "hard_floor_tool_names",
    "hash_tool_args",
    "policy_context_from_snapshot",
    "tier_required_for_feature",
    "validate_tool_policy_matrix",
]

"""角色服务层 — 全部跨表事务收在这里，router 只做参数与响应整形。

并发纪律（design.md D1）：
- 单格写入 = 条件 UPDATE（WHERE id=? AND rev=?），rowcount==0 才 409——
  SQLite 无 SELECT FOR UPDATE，"读-比较-ORM 赋值"在并发下必丢字。
- 设主角 = 同事务"先降后升"，两条 UPDATE 之间显式 flush（部分唯一索引）。
- seq 取号 = novels.character_seq_high 计数器同事务读改写（单调不复用）。
- 破坏性操作（删除/合并/删关系）写 character_ops 前像；撤销按前像同事务重放。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import attributes

from models.character import Character, CharacterGate, CharacterOp, CharacterRelation
from models.project import Novel
from models.volume import Volume
from settings.character_model import (
    COG_KEYS,
    DOSSIER_FIELDS,
    DOSSIER_KEYS,
    RELATION_TYPES,
    ROLES,
    book_characters_gate,
    gate_fingerprint,
)

UNDO_TTL_SECONDS = 600

# 允许单格写入的字段（白名单；dossier.<k>/cog.<k> 的 k 也在各自键集内）
_PATCH_ROOTS = {"name", "aliases", "role", "persona"}

# 建卡扩参（c-character-intro 决策 6）：persona 一句人设与 prefill 预填的 clamp 界
PERSONA_MAX = 300
# prefill 白名单：DOSSIER_FILL_KEYS 里只放「剧情定位」「背景」两格（其余格不预填）
PREFILL_KEYS = ("plot", "background")

# 批量导入落库护栏（c-char-batch-import）：aliases ≤20 条各 50 字、八格各 300 字、name ≤50
ALIAS_MAX = 50
ALIAS_MAX_COUNT = 20
DOSSIER_CELL_MAX = 300
NAME_MAX = 50
_DOSSIER_LABELS = {f["k"]: f["label"] for f in DOSSIER_FIELDS}


class Conflict(Exception):
    """rev 冲突 / 语义冲突（409）。detail 直接给前端。"""

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.detail = {"code": code, "message": message, **extra}


class Unprocessable(Exception):
    """语义拒绝（400 / 422）。"""

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.detail = {"code": code, "message": message, **extra}


def _json_dumps(data) -> str:
    return json.dumps(data, ensure_ascii=False)


def card_to_dict(ch: Character) -> dict:
    """显式白名单整形——禁止 model_dump() 直出（legacy 不得出现在任何响应）。"""
    return {
        "id": ch.id,
        "novel_id": ch.novel_id,
        "seq": ch.seq,
        "code": f"C-{ch.seq:04d}",
        "name": ch.name,
        "aliases": json.loads(ch.aliases or "[]"),
        "role": ch.role,
        "persona": ch.persona,
        "dossier": json.loads(ch.dossier or "{}"),
        "cog": json.loads(ch.cog or "{}"),
        "rev": ch.rev,
        "created_at": ch.created_at.isoformat() if ch.created_at else None,
        "updated_at": ch.updated_at.isoformat() if ch.updated_at else None,
    }


def rel_to_dict(rel: CharacterRelation, other_name: str = "") -> dict:
    return {
        "id": rel.id,
        "owner_id": rel.owner_id,
        "other_id": rel.other_id,
        "other_name": other_name,
        "rel_type": rel.rel_type,
        "stance": rel.stance,
        "note": rel.note,
        "ch_ref": rel.ch_ref,
        "rev": rel.rev,
    }


async def _load_card(session: AsyncSession, novel_id: str, character_id: str) -> Character:
    ch = await session.get(Character, character_id)
    if ch is None or ch.novel_id != novel_id:
        raise Unprocessable("not_found", "角色不存在或已删除")
    return ch


async def _card_view(session: AsyncSession, ch: Character) -> dict:
    view = card_to_dict(ch)
    view["first_chapter"] = (await _first_chapters(session, ch.novel_id)).get(ch.id)
    rels = (
        await session.scalars(
            select(CharacterRelation).where(CharacterRelation.owner_id == ch.id)
        )
    ).all()
    names = await _names_by_ids(session, [r.other_id for r in rels])
    view["relations"] = [
        rel_to_dict(r, names.get(r.other_id, "")) for r in rels
    ]
    return view


async def _names_by_ids(session: AsyncSession, ids: list[str]) -> dict[str, str]:
    if not ids:
        return {}
    rows = (
        await session.scalars(
            select(Character).where(Character.id.in_(ids))
        )
    ).all()
    return {r.id: r.name for r in rows}


async def _resolve_character(session: AsyncSession, novel_id: str, name: str) -> Character | None:
    """名字/别名 → 卡（别名命中；同书内名字唯一由 DB 保证）。"""
    rows = (
        await session.scalars(
            select(Character).where(
                Character.novel_id == novel_id, Character.name == name
            )
        )
    ).all()
    if rows:
        return rows[0]
    cards = (
        await session.scalars(
            select(Character).where(Character.novel_id == novel_id)
        )
    ).all()
    for card in cards:
        try:
            aliases = json.loads(card.aliases or "[]")
        except (TypeError, ValueError):
            aliases = []
        if name in aliases:
            return card
    return None


async def _first_chapters(session: AsyncSession, novel_id: str) -> dict[str, int]:
    """首次出场＝出场章最小阅读序（卷×1000+章）的章号；一次 GROUP BY 给全。"""
    from models.chapter import Chapter, ChapterCharacter

    rows = (
        await session.execute(
            select(
                ChapterCharacter.character_id,
                func.min(Volume.volume_no * 1000 + Chapter.chapter_no),
            )
            .join(Chapter, Chapter.id == ChapterCharacter.chapter_id)
            .join(Volume, Volume.id == Chapter.volume_id)
            .where(
                Chapter.project_id == novel_id,
                ChapterCharacter.character_id.isnot(None),
            )
            .group_by(ChapterCharacter.character_id)
        )
    ).all()
    return {cid: int(key) % 1000 for cid, key in rows if cid}


async def list_characters(session: AsyncSession, novel_id: str) -> dict:
    """列表聚合，一次给全（tasks 2.3）：含编号、类型、缺口、门禁摘要。"""
    from settings.character_model import card_gaps

    cards = (
        await session.scalars(
            select(Character).where(Character.novel_id == novel_id).order_by(Character.seq)
        )
    ).all()
    firsts = await _first_chapters(session, novel_id)
    items = []
    for ch in cards:
        view = card_to_dict(ch)
        view["gaps"] = card_gaps(_card_full(ch))
        view["first_chapter"] = firsts.get(ch.id)
        items.append(view)
    prot = next((c for c in cards if c.role == "主角"), None)
    gate_cards = [_card_full(c) for c in cards]
    gate = book_characters_gate(gate_cards)
    gate_row = await session.get(CharacterGate, novel_id)
    return {
        "count": len(items),
        "protagonist_id": prot.id if prot else None,
        "gate": {"ok": gate["ok"], "no_protagonist": gate["no_protagonist"]},
        "confirmed": gate_row is not None,
        "items": items,
    }


def _card_full(ch: Character) -> dict:
    return {
        "seq": ch.seq,
        "name": ch.name,
        "role": ch.role,
        "persona": ch.persona,
        "dossier": json.loads(ch.dossier or "{}"),
        "cog": json.loads(ch.cog or "{}"),
    }


def _display_name(name: str) -> str:
    """占位名（\u0000+uuid 段，空名唯一键安全）在收据与提示里一律显示「未命名」"""
    return "未命名" if name.startswith("\u0000") else name


async def create_character(
    session: AsyncSession, novel_id: str, name: str, role: str = "配角",
    persona: str = "", prefill: dict | None = None,
    aliases: list | None = None, dossier: dict | None = None,
    cog: dict | None = None, *, commit: bool = True,
) -> Character:
    """建卡（c-character-intro 决策 6 向后兼容扩参）：可选 persona（clamp 300）＋
    prefill（白名单硬校验只收 dossier.plot/background——非法键 400，不静默丢）。
    c-char-batch-import 再扩：可选 aliases（≤20 条各 50 字）＋ dossier（白名单八格
    逐格 300，非法键/形态 400 点名），与 prefill 并存、同格 dossier 胜——批量导入
    每卡恰一次请求、单事务原子落卡。

    单事务落卡：校验全在写入前，失败不留半张卡、不烧 seq 号。
    """
    if role not in ROLES:
        raise Unprocessable("invalid_role", f"角色类型只能是 {'/'.join(ROLES)}")
    persona = str(persona or "").strip()[:PERSONA_MAX]
    dossier = {**_prefill_dossier(prefill), **_import_dossier(dossier)}
    clean_aliases = _import_aliases(aliases)
    name = (name or "").strip()[:NAME_MAX]
    if not name:
        # 空名允许（作者可以从称呼写起），但 DB 的 UNIQUE(novel_id, name) 会对空串撞车
        # → 空名用占位（唯一 uuid 段），展示层把空名显示为「未命名」
        name = f"\u0000{uuid.uuid4().hex[:12]}"
    taken = (
        await session.scalars(
            select(Character).where(Character.novel_id == novel_id, Character.name == name)
        )
    ).first()
    if taken:
        raise Conflict("name_taken", f"已有角色叫「{name}」，换一个名字")
    novel = await session.get(Novel, novel_id)
    if novel is None:
        raise Unprocessable("not_found", "书不存在")
    novel.character_seq_high += 1
    ch_kwargs: dict = {
        "novel_id": novel_id,
        "seq": novel.character_seq_high,
        "name": name,
        "role": role,
        "persona": persona,
        "dossier": _json_dumps(dossier),
    }
    clean_cog = _import_cog(cog)
    if clean_cog:
        ch_kwargs["cog"] = _json_dumps(clean_cog)
    if clean_aliases:
        ch_kwargs["aliases"] = _json_dumps(clean_aliases)
    ch = Character(**ch_kwargs)
    session.add(ch)
    await session.flush()
    if role == "主角":
        await _demote_other_protagonists(session, novel_id, keep_id=ch.id)
    # adopt_artifact 命令在自己的 SAVEPOINT 里调用：commit=False 时由调用方统一
    # 提交/回滚，避免中途 commit 后后续产物状态失败留下半建角色。
    if commit:
        await session.commit()
    else:
        await session.flush()
    await session.refresh(ch)
    return ch


def _import_cog(cog: dict | None) -> dict:
    """认知格白名单（c-character-library：库卡整卡导入用；只收 COG_KEYS、逐格 clamp 300）。

    与 _import_dossier 同纪律：非法键/非字符串一律 400 点名，不静默丢。
    """
    if cog is None:
        return {}
    if not isinstance(cog, dict):
        raise Unprocessable("invalid_cog", "认知格只能是对象")
    bad = [k for k in cog if k not in COG_KEYS]
    if bad:
        raise Unprocessable(
            "invalid_cog", f"认知格里有不认识的格：{'、'.join(sorted(bad))}"
        )
    out: dict = {}
    for k, v in cog.items():
        text = str(v or "").strip()[:DOSSIER_CELL_MAX]
        if text:
            out[k] = text
    return out


def _prefill_dossier(prefill) -> dict:
    """prefill 白名单（只收 DOSSIER_FILL_KEYS 的 plot/background，各 clamp 300）。

    非法键/非字符串值/非对象一律 400——router 裸 dict 透传的口在这里收（决策 6）。
    """
    if prefill is None:
        return {}
    if not isinstance(prefill, dict):
        raise Unprocessable("invalid_prefill", "预填只能是对象，且只收「剧情定位」「背景」两格")
    bad = [k for k in prefill if k not in PREFILL_KEYS]
    if bad:
        raise Unprocessable(
            "invalid_prefill",
            f"预填不收这些格：{'、'.join(sorted(bad))}——只收「剧情定位」（plot）与「背景」（background）",
        )
    out: dict = {}
    for k in PREFILL_KEYS:
        v = prefill.get(k)
        if v is None:
            continue
        if not isinstance(v, str):
            raise Unprocessable("invalid_prefill", f"「{k}」的预填值只能是文字")
        v = v.strip()[:PERSONA_MAX]
        if v:
            out[k] = v
    return out


def _import_dossier(dossier) -> dict:
    """批量导入的 dossier 白名单（c-char-batch-import）：严格取 DOSSIER_KEYS 八格、
    逐格 strip+clamp 300、空值丢弃；非对象/非法键/非字符串值一律 400 并点名。"""
    if dossier is None:
        return {}
    if not isinstance(dossier, dict):
        raise Unprocessable(
            "invalid_dossier",
            "档案只能是对象，且只收这八格："
            + "、".join(_DOSSIER_LABELS[k] for k in DOSSIER_KEYS),
        )
    bad = [k for k in dossier if k not in DOSSIER_KEYS]
    if bad:
        known = "、".join(_DOSSIER_LABELS[k] for k in DOSSIER_KEYS)
        raise Unprocessable(
            "invalid_dossier",
            f"档案不收这些格：{'、'.join(sorted(bad))}——只收：{known}",
        )
    out: dict = {}
    for k in DOSSIER_KEYS:
        v = dossier.get(k)
        if v is None or v == "":
            continue
        if not isinstance(v, str):
            raise Unprocessable(
                "invalid_dossier", f"「{_DOSSIER_LABELS[k]}」这一格只能填文字"
            )
        v = v.strip()[:DOSSIER_CELL_MAX]
        if v:
            out[k] = v
    return out


def _import_aliases(aliases) -> list[str]:
    """批量导入的别名护栏（c-char-batch-import）：list[str] → strip → 空串丢 →
    每条截 50 字 → 只留前 20 条；非列表/非字符串元素一律 400。"""
    if aliases is None:
        return []
    if not isinstance(aliases, list) or any(not isinstance(a, str) for a in aliases):
        raise Unprocessable("invalid_aliases", "别名只能是文字列表")
    out: list[str] = []
    for a in aliases:
        a = a.strip()[:ALIAS_MAX]
        if a:
            out.append(a)
        if len(out) >= ALIAS_MAX_COUNT:
            break
    return out


async def patch_character(
    session: AsyncSession, novel_id: str, character_id: str,
    path: str, value: Any, base_rev: int,
) -> dict:
    """单格写入：条件 UPDATE（CAS）。返回新 rev。"""
    ch = await _load_card(session, novel_id, character_id)
    if not isinstance(base_rev, int) or base_rev != ch.rev:
        raise Conflict(
            "rev_conflict",
            "这一格已被其它改动更新，请刷新后重试",
            field=path, current=_read_field(ch, path), rev=ch.rev,
        )
    if path in _PATCH_ROOTS:
        if path == "name":
            new_name = str(value or "").strip()
            if new_name:
                taken = (
                    await session.scalars(
                        select(Character).where(
                            Character.novel_id == novel_id,
                            Character.name == new_name,
                            Character.id != character_id,
                        )
                    )
                ).first()
                if taken:
                    raise Conflict("name_taken", f"已有角色叫「{new_name}」，换一个名字")
            elif not str(ch.name or "").startswith("\u0000"):
                # 清空 = 回到未命名占位（create 同款哨兵）；直接写 "" 会让第二张
                # 空名卡撞 uq_char_novel_name → 500（review P2）
                value = f"\u0000{uuid.uuid4().hex[:12]}"
        if path == "role":
            if value not in ROLES:
                raise Unprocessable("invalid_role", f"角色类型只能是 {'/'.join(ROLES)}")
            await _promote_to_protagonist(session, novel_id, character_id, value, base_rev)
            await session.commit()
            await session.refresh(ch)
            return {"rev": ch.rev}
        col = getattr(Character, path)
        extra: dict = {}
        if path == "aliases":
            if not isinstance(value, list) or not all(isinstance(a, str) for a in value):
                raise Unprocessable("invalid_aliases", "别名需要是字符串列表")
            value = _json_dumps(value)
        stmt = (
            update(Character)
            .where(Character.id == character_id, Character.rev == base_rev)
            .values({col.name: value, "rev": Character.rev + 1, **extra})
        )
        result = await session.execute(stmt)
        if result.rowcount == 0:
            raise Conflict(
                "rev_conflict", "这一格已被其它改动更新，请刷新后重试",
                field=path, current=_read_field(ch, path), rev=ch.rev,
            )
    elif path.startswith(("dossier.", "cog.")):
        bucket, key = path.split(".", 1)
        allowed = DOSSIER_KEYS if bucket == "dossier" else COG_KEYS
        if key not in allowed:
            raise Unprocessable("unknown_field", f"没有「{path}」这一格")
        current = json.loads(getattr(ch, bucket) or "{}")
        current[key] = str(value or "")
        stmt = (
            update(Character)
            .where(Character.id == character_id, Character.rev == base_rev)
            .values({bucket: _json_dumps(current), "rev": Character.rev + 1})
        )
        result = await session.execute(stmt)
        if result.rowcount == 0:
            raise Conflict(
                "rev_conflict", "这一格已被其它改动更新，请刷新后重试",
                field=path, current=_read_field(ch, path), rev=ch.rev,
            )
    else:
        raise Unprocessable("unknown_field", f"没有「{path}」这一格")
    await session.commit()
    await session.refresh(ch)
    return {"rev": ch.rev}


def _read_field(ch: Character, path: str):
    if path in _PATCH_ROOTS:
        if path == "aliases":
            return json.loads(ch.aliases or "[]")
        return getattr(ch, path)
    bucket, key = path.split(".", 1)
    return json.loads(getattr(ch, bucket) or "{}").get(key)


async def _demote_other_protagonists(
    session: AsyncSession, novel_id: str, keep_id: str
) -> None:
    # 先降级 + 显式 flush——部分唯一索引下"先升后降"会在 unit-of-work 排序上撞索引
    await session.execute(
        update(Character)
        .where(
            Character.novel_id == novel_id,
            Character.role == "主角",
            Character.id != keep_id,
        )
        .values(role="配角")
    )
    await session.flush()


async def _promote_to_protagonist(
    session: AsyncSession, novel_id: str, character_id: str, new_role: str, base_rev: int
) -> None:
    if new_role == "主角":
        await _demote_other_protagonists(session, novel_id, keep_id=character_id)
        stmt = (
            update(Character)
            .where(Character.id == character_id, Character.rev == base_rev)
            .values(role="主角", rev=Character.rev + 1)
        )
        result = await session.execute(stmt)
        if result.rowcount == 0:
            raise Conflict("rev_conflict", "这一格已被其它改动更新，请刷新后重试", field="role")
        # 门禁存档作废（内容有变）
        await session.execute(
            delete(CharacterGate).where(CharacterGate.novel_id == novel_id)
        )
    else:
        stmt = (
            update(Character)
            .where(Character.id == character_id, Character.rev == base_rev)
            .values(role=new_role, rev=Character.rev + 1)
        )
        result = await session.execute(stmt)
        if result.rowcount == 0:
            raise Conflict("rev_conflict", "这一格已被其它改动更新，请刷新后重试", field="role")
        await session.execute(
            delete(CharacterGate).where(CharacterGate.novel_id == novel_id)
        )


async def _snapshot_card(session: AsyncSession, ch: Character) -> dict:
    view = card_to_dict(ch)
    rels = (
        await session.scalars(
            select(CharacterRelation).where(
                (CharacterRelation.owner_id == ch.id)
                | (CharacterRelation.other_id == ch.id)
            )
        )
    ).all()
    view["relations"] = [rel_to_dict(r) for r in rels]
    return view


async def delete_character(
    session: AsyncSession, novel_id: str, character_id: str, user_id: str | None = None,
) -> dict:
    ch = await _load_card(session, novel_id, character_id)
    # 先验卡再删头像：卡不存在时不能留下“图已删、卡还在”的半截状态。
    # 删除卡与删头像在同一事务提交；撤销只恢复卡，不恢复头像（已拍板假设）。
    from image_assets.service import delete_assets_for_character

    await delete_assets_for_character(session, novel_id, character_id, user_id)
    before = await _snapshot_card(session, ch)
    token = uuid.uuid4().hex
    await session.execute(
        delete(CharacterRelation).where(
            (CharacterRelation.owner_id == character_id)
            | (CharacterRelation.other_id == character_id)
        )
    )
    await session.delete(ch)
    await session.execute(
        delete(CharacterGate).where(CharacterGate.novel_id == novel_id)
    )
    session.add(CharacterOp(
        novel_id=novel_id, kind="delete", before=_json_dumps(before),
        undo_token=token,
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=UNDO_TTL_SECONDS),
    ))
    await session.commit()
    return {
        "receipt": f"已删除《{_display_name(ch.name)}》",
        "undo": {"op_id": token},
    }


async def merge_character(
    session: AsyncSession, novel_id: str, source_id: str, target_id: str,
    user_id: str | None = None,
) -> dict:
    if source_id == target_id:
        raise Unprocessable("same_card", "不能把一张卡并进它自己")
    src = await _load_card(session, novel_id, source_id)
    tgt = await _load_card(session, novel_id, target_id)
    before_src = await _snapshot_card(session, src)
    # 目标卡的既有关系必须进前像：undo 会清掉触及目标卡的全部关系再重建，
    # 不快照它们就会被一并抹掉（review P1）
    before_tgt = card_to_dict(tgt)
    before_tgt["relations"] = [
        rel_to_dict(r)
        for r in await session.scalars(
            select(CharacterRelation).where(
                (CharacterRelation.owner_id == target_id)
                | (CharacterRelation.other_id == target_id)
            )
        )
    ]
    filled_count = 0

    # 空格用来源卡补齐；目标已有的字不动
    if not tgt.persona.strip() and src.persona.strip():
        tgt.persona = src.persona
        filled_count += 1
    tgt_dossier = json.loads(tgt.dossier or "{}")
    src_dossier = json.loads(src.dossier or "{}")
    for key in DOSSIER_KEYS:
        if not str(tgt_dossier.get(key) or "").strip() and str(src_dossier.get(key) or "").strip():
            tgt_dossier[key] = src_dossier[key]
            filled_count += 1
    tgt.dossier = _json_dumps(tgt_dossier)
    tgt_cog = json.loads(tgt.cog or "{}")
    src_cog = json.loads(src.cog or "{}")
    for key in COG_KEYS:
        if not str(tgt_cog.get(key) or "").strip() and str(src_cog.get(key) or "").strip():
            tgt_cog[key] = src_cog[key]
            filled_count += 1
    tgt.cog = _json_dumps(tgt_cog)

    # 名字并入别名（去重；空名占位不入别名）
    aliases = json.loads(tgt.aliases or "[]")
    for candidate in [src.name, *json.loads(src.aliases or "[]")]:
        if candidate and not candidate.startswith("\u0000") and candidate not in aliases:
            aliases.append(candidate)
    tgt.aliases = _json_dumps(aliases)

    # 关系改指：自己写的并进目标；别人写给他的改指目标
    moved = 0
    dropped = 0
    rels = (
        await session.scalars(
            select(CharacterRelation).where(
                (CharacterRelation.owner_id == source_id)
                | (CharacterRelation.other_id == source_id)
            )
        )
    ).all()
    # 先删"改指后会撞唯一键"的现存行：目标卡与 X 已有一条，而 source 与 X 也有一条
    # → 保留目标卡那条，source 的这条进前像（撤销时随源卡关系一起回来）
    for rel in list(rels):
        if rel.owner_id == source_id:
            clash = (
                await session.scalars(
                    select(CharacterRelation).where(
                        CharacterRelation.owner_id == target_id,
                        CharacterRelation.other_id == rel.other_id,
                        CharacterRelation.id != rel.id,
                    )
                )
            ).first()
            if clash is not None:
                await session.delete(rel)
                dropped += 1
                rels.remove(rel)
        elif rel.other_id == source_id:
            clash = (
                await session.scalars(
                    select(CharacterRelation).where(
                        CharacterRelation.other_id == target_id,
                        CharacterRelation.owner_id == rel.owner_id,
                        CharacterRelation.id != rel.id,
                    )
                )
            ).first()
            if clash is not None:
                await session.delete(rel)
                dropped += 1
                rels.remove(rel)
    for rel in rels:
        if rel.owner_id == source_id:
            rel.owner_id = target_id
            moved += 1
        elif rel.other_id == source_id:
            rel.other_id = target_id
            moved += 1
    # 自环消解 + 同对端兜底去重（跨批引入的重复）
    seen: dict[tuple[str, str], CharacterRelation] = {}
    for rel in (
        await session.scalars(
            select(CharacterRelation).where(
                (CharacterRelation.owner_id == target_id)
                | (CharacterRelation.other_id == target_id)
            )
        )
    ).all():
        if rel.owner_id == rel.other_id:
            await session.delete(rel)
            dropped += 1
            continue
        key_pair = (rel.owner_id, rel.other_id)
        if key_pair in seen:
            kept = seen[key_pair]
            if not kept.stance and rel.stance:
                kept.stance = rel.stance
            if not kept.note and rel.note:
                kept.note = rel.note
            await session.delete(rel)
            dropped += 1
            continue
        seen[key_pair] = rel
    tgt.rev += 1

    # 主角身份随内容走；合并=源卡消失，头像随卡一起清理
    from image_assets.service import delete_assets_for_character
    await delete_assets_for_character(session, novel_id, source_id, user_id)
    was_protagonist = src.role == "主角"
    await session.delete(src)
    await session.execute(
        delete(CharacterGate).where(CharacterGate.novel_id == novel_id)
    )
    if was_protagonist:
        await _demote_other_protagonists(session, novel_id, keep_id=tgt.id)
        tgt.role = "主角"

    token = uuid.uuid4().hex
    session.add(CharacterOp(
        novel_id=novel_id, kind="merge",
        before=_json_dumps({"source": before_src, "target": before_tgt}),
        undo_token=token,
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=UNDO_TTL_SECONDS),
    ))
    await session.commit()
    await session.refresh(tgt)
    return {
        "receipt": (
            f"已把《{_display_name(src.name)}》并进《{_display_name(tgt.name)}》——"
            f"补 {filled_count} 处空格、关系归并 {moved} 段（去重 {dropped} 段）"
        ),
        "undo": {"op_id": token},
        "target": card_to_dict(tgt),
    }


async def undo_op(session: AsyncSession, novel_id: str, token: str) -> dict:
    op = (
        await session.scalars(
            select(CharacterOp).where(
                CharacterOp.novel_id == novel_id, CharacterOp.undo_token == token
            )
        )
    ).first()
    if op is None:
        raise Unprocessable("not_found", "没有这次操作的撤销记录")
    if op.undone_at is not None:
        raise Conflict("already_undone", "这次操作已经撤销过了")
    if op.expires_at < datetime.now(UTC).replace(tzinfo=None):
        raise Conflict("undo_expired", "撤销窗口已过，无法撤回")
    before = json.loads(op.before or "{}")

    if op.kind == "delete":
        await _restore_card(session, before)
        for rel in before.get("relations") or []:
            session.add(CharacterRelation(
                novel_id=novel_id, owner_id=rel["owner_id"], other_id=rel["other_id"],
                rel_type=rel["rel_type"], stance=rel["stance"], note=rel["note"],
                ch_ref=rel["ch_ref"],
            ))
    elif op.kind == "merge":
        # 撤销 = 重建源卡 + 恢复目标卡改前的样子 + 关系改回 + 恢复被去重删除的行
        await _restore_card(session, before.get("source") or {})
        tgt_before = before.get("target") or {}
        tgt = await _load_card(session, novel_id, tgt_before["id"])
        _overwrite_from_snapshot(tgt, tgt_before)
        # 现存触及目标卡的关系全部清掉，按前像重建——源卡的与目标卡自己的都要
        # （目标卡自己的关系在合并时虽未被移动，但 undo 的清理是全量清除）
        await session.execute(
            delete(CharacterRelation).where(
                (CharacterRelation.owner_id == tgt_before["id"])
                | (CharacterRelation.other_id == tgt_before["id"])
            )
        )
        for side in ("source", "target"):
            for rel in (before.get(side) or {}).get("relations") or []:
                session.add(CharacterRelation(
                    novel_id=novel_id, owner_id=rel["owner_id"], other_id=rel["other_id"],
                    rel_type=rel["rel_type"], stance=rel["stance"], note=rel["note"],
                    ch_ref=rel["ch_ref"],
                ))
    elif op.kind == "relation_delete":
        for rel in before.get("relations") or []:
            session.add(CharacterRelation(
                novel_id=novel_id, owner_id=rel["owner_id"], other_id=rel["other_id"],
                rel_type=rel["rel_type"], stance=rel["stance"], note=rel["note"],
                ch_ref=rel["ch_ref"],
            ))

    # 撤销也作废门禁存档（内容回到确认前的样子）
    await session.execute(
        delete(CharacterGate).where(CharacterGate.novel_id == novel_id)
    )
    op.undone_at = datetime.now(UTC).replace(tzinfo=None)
    await session.commit()
    return {"ok": True, "receipt": "已撤销，恢复到操作前"}


def _overwrite_from_snapshot(ch: Character, snap: dict) -> None:
    ch.name = snap.get("name", ch.name)
    ch.aliases = _json_dumps(snap.get("aliases", json.loads(ch.aliases or "[]")))
    ch.role = snap.get("role", ch.role)
    ch.persona = snap.get("persona", ch.persona)
    ch.dossier = _json_dumps(snap.get("dossier", json.loads(ch.dossier or "{}")))
    ch.cog = _json_dumps(snap.get("cog", json.loads(ch.cog or "{}")))
    ch.seq = snap.get("seq", ch.seq)


async def _restore_card(session: AsyncSession, snap: dict) -> Character:
    existing = await session.get(Character, snap.get("id") or "")
    if existing is not None:
        _overwrite_from_snapshot(existing, snap)
        return existing
    ch = Character(
        id=snap["id"], novel_id=snap["novel_id"], seq=snap["seq"],
        name=snap.get("name", ""), aliases=_json_dumps(snap.get("aliases", [])),
        role=snap.get("role", "配角"), persona=snap.get("persona", ""),
        dossier=_json_dumps(snap.get("dossier", {})),
        cog=_json_dumps(snap.get("cog", {})),
        legacy=_json_dumps(snap.get("legacy", {})),
    )
    session.add(ch)
    await session.flush()
    # 计数器不能倒退（防复用）
    novel = await session.get(Novel, snap["novel_id"])
    if novel is not None and snap.get("seq", 0) > novel.character_seq_high:
        novel.character_seq_high = snap["seq"]
    return ch


async def upsert_relation(
    session: AsyncSession, novel_id: str, owner_id: str, other_id: str,
    rel_type: str, stance: str, note: str, ch_ref: str = "",
) -> CharacterRelation:
    if owner_id == other_id:
        raise Unprocessable("self_relation", "不能把关系记到自己头上")
    if rel_type not in RELATION_TYPES:
        raise Unprocessable("invalid_rel_type", f"关系类型只能是 {'/'.join(RELATION_TYPES)}")
    await _load_card(session, novel_id, owner_id)
    await _load_card(session, novel_id, other_id)
    rel = (
        await session.scalars(
            select(CharacterRelation).where(
                CharacterRelation.owner_id == owner_id,
                CharacterRelation.other_id == other_id,
            )
        )
    ).first()
    if rel is None:
        rel = CharacterRelation(
            novel_id=novel_id, owner_id=owner_id, other_id=other_id,
            rel_type=rel_type, stance=stance, note=note, ch_ref=ch_ref,
        )
        session.add(rel)
    else:
        rel.rel_type = rel_type
        rel.stance = stance
        rel.note = note
        rel.rev += 1
    # 关系变更 bump 双方卡的 rev（前端单格 PATCH 的 rev 依据）
    await session.execute(
        update(Character).where(Character.id == owner_id).values(rev=Character.rev + 1)
    )
    await session.execute(
        update(Character).where(Character.id == other_id).values(rev=Character.rev + 1)
    )
    await session.commit()
    await session.refresh(rel)
    return rel


async def delete_relation(
    session: AsyncSession, novel_id: str, owner_id: str, other_id: str
) -> dict:
    rel = (
        await session.scalars(
            select(CharacterRelation).where(
                CharacterRelation.owner_id == owner_id,
                CharacterRelation.other_id == other_id,
            )
        )
    ).first()
    if rel is None:
        raise Unprocessable("not_found", "没有这段关系记录")
    snap = rel_to_dict(rel)
    before = {"relations": [snap]}
    token = uuid.uuid4().hex
    await session.delete(rel)
    await session.execute(
        update(Character).where(Character.id == owner_id).values(rev=Character.rev + 1)
    )
    session.add(CharacterOp(
        novel_id=novel_id, kind="relation_delete", before=_json_dumps(before),
        undo_token=token,
        expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=UNDO_TTL_SECONDS),
    ))
    await session.commit()
    return {"receipt": "已删掉这段关系", "undo": {"op_id": token}}


async def gate_status(session: AsyncSession, novel_id: str) -> dict | None:
    """第三态派生：确认存档 vs 当前内容。stale = 指纹或主角 id 不一致。"""
    gate = await session.get(CharacterGate, novel_id)
    if gate is None:
        return None
    cards = (
        await session.scalars(
            select(Character).where(Character.novel_id == novel_id)
        )
    ).all()
    current_fp = gate_fingerprint([_card_full(c) for c in cards])
    prot = next((c for c in cards if c.role == "主角"), None)
    stale = (
        gate.fingerprint != current_fp
        or gate.protagonist_id != (prot.id if prot else None)
    )
    return {
        "confirmed": True,
        "stale": stale,
        "confirmed_at": gate.confirmed_at.isoformat() if gate.confirmed_at else None,
    }


async def confirm_characters(session: AsyncSession, novel_id: str, first: bool) -> dict:
    """确认门禁（两档）。通过则落 character_gate（确认存档）。"""
    cards = (
        await session.scalars(
            select(Character).where(Character.novel_id == novel_id)
        )
    ).all()
    gate = book_characters_gate([_card_full(c) for c in cards], first=first)
    if gate["no_protagonist"]:
        raise Unprocessable(
            "no_protagonist", "先立主角：在卡头把谁设为「主角」"
        )
    if not gate["ok"]:
        first_miss = gate["missing"][0]
        more = f"（共 {len(gate['missing'])} 张卡）" if len(gate["missing"]) > 1 else ""
        raise Unprocessable(
            "incomplete",
            f"还差：{first_miss['name']}缺 {'、'.join(first_miss['fields'])}{more}",
            missing=gate["missing"],
        )
    prot = next(c for c in cards if c.role == "主角")
    fp = gate_fingerprint([_card_full(c) for c in cards])
    row = await session.get(CharacterGate, novel_id)
    if row is None:
        session.add(CharacterGate(
            novel_id=novel_id, protagonist_id=prot.id, fingerprint=fp,
        ))
    else:
        row.protagonist_id = prot.id
        row.fingerprint = fp
        row.confirmed_at = datetime.now(UTC).replace(tzinfo=None)
        row.rev += 1
    await session.commit()
    return {"ok": True, "type": "characters", "confirmed": True}


_ = attributes  # 保持 import（sqlalchemy.attributes 供后续审计扩展）


def _ref_order_key(ref: str) -> tuple[int, int] | None:
    """章 ref → (volume_no, chapter_no)；解析失败返回 None（story_state 同 idiom）。

    与 story_state._ref_key 的差别：后者解析失败给 (10**9, 10**9)（恒落在截点后），
    这里调用方要区分「解析不了」与「在口径点之后」——解析不了的存量 ref 不收窄。"""
    try:
        v = int(ref.split("-")[1])
        c = int(ref.rsplit("ch-", 1)[-1].split("-")[0])
        return (v, c)
    except (IndexError, ValueError):
        return None


async def relations_graph(
    session: AsyncSession,
    novel_id: str,
    *,
    up_to_ref: str | None = None,
    volume_no: int | None = None,
) -> dict:
    """关系图（workbench 角色关系页签）：节点=角色，边=单向视角关系。

    边带来源章 ref（origin_chapter，可空）；孤立角色也返回（无边的节点）。
    口径（c-rel-graph-cast-filter，随章走）：up_to_ref＝章态（截至该章含该章）、
    volume_no＝卷态（截至该卷末）——节点/边按章纲出场角色登记集收窄（chapter_characters
    ⋈ 主线章，按 (volume_no, chapter_no) 累计；登记判角色 id 与现名），设定边按
    origin 章序收窄（来源章在口径点之后不上图；空 origin＝开书设定恒在）；响应附
    cast_names（登记名清单，含登记过但卡已删的名，前端虚线占位用）。
    缺省＝全书视图，不过滤；up_to_ref 找不到章 → 回落全书（与 dossier/preview 同先例）。"""
    from models.chapter import Chapter, ChapterCharacter

    cards = (
        await session.scalars(
            select(Character).where(Character.novel_id == novel_id).order_by(Character.seq)
        )
    ).all()
    rels = (
        await session.scalars(
            select(CharacterRelation).where(CharacterRelation.novel_id == novel_id)
        )
    ).all()
    names = await _names_by_ids(session, [r.other_id for r in rels])
    # 来源章 ref（含存量 ch_ref 回填结果）：一次取本章全部章 ref
    chapter_refs = {
        c.id: c.ref
        for c in await session.scalars(
            select(Chapter).where(Chapter.project_id == novel_id)
        )
    }
    chapter_ids_by_ref = {ref: cid for cid, ref in chapter_refs.items()}

    def _origin_ref(rel: CharacterRelation) -> str:
        if rel.origin_chapter_id and rel.origin_chapter_id in chapter_refs:
            return chapter_refs[rel.origin_chapter_id]
        return rel.ch_ref or ""
    by_id = {c.id: c for c in cards}

    # ── 口径：章序截止点＋登记集（角色 id 集＋现名集）─────────────────
    cutoff: tuple[int, int] | None = None
    if up_to_ref:
        row = (
            await session.execute(
                select(Volume.volume_no, Chapter.chapter_no)
                .join(Volume, Volume.id == Chapter.volume_id)
                .where(Chapter.project_id == novel_id, Chapter.ref == up_to_ref)
            )
        ).first()
        if row is not None:
            cutoff = (row[0], row[1])
        else:
            up_to_ref = None  # 找不到章 → 回落全书（与 preview 同先例）
    if cutoff is None and volume_no is not None:
        cutoff = (volume_no, 10**9)
    scoped = cutoff is not None

    cast_ids: set[str] = set()
    cast_names: set[str] = set()
    if scoped:
        scope_ids = [
            cid
            for cid, vol_no, ch_no in (
                await session.execute(
                    select(Chapter.id, Volume.volume_no, Chapter.chapter_no)
                    .join(Volume, Volume.id == Chapter.volume_id)
                    .where(Chapter.project_id == novel_id, Chapter.ghost_of.is_(None))
                    .order_by(Volume.volume_no, Chapter.chapter_no)
                )
            ).all()
            if (vol_no, ch_no) <= cutoff
        ]
        if scope_ids:
            for char_id, snap, cur in (
                await session.execute(
                    select(
                        ChapterCharacter.character_id,
                        ChapterCharacter.character_name,
                        Character.name,
                    )
                    .join(Chapter, Chapter.id == ChapterCharacter.chapter_id)
                    .outerjoin(Character, Character.id == ChapterCharacter.character_id)
                    .where(Chapter.id.in_(scope_ids))
                )
            ).all():
                # 登记名：现名优先（卡改名后按 id 命中仍取到新名）；卡已删留快照名
                nm = (cur or snap or "").strip()
                if char_id:
                    cast_ids.add(char_id)
                if nm:
                    cast_names.add(nm)

    def _endpoint_in(char_id: str, nm: str) -> bool:
        if not scoped:
            return True
        return char_id in cast_ids or nm.strip() in cast_names

    edges = []
    for r in rels:
        owner_name = by_id[r.owner_id].name if r.owner_id in by_id else ""
        other_name = names.get(r.other_id, r.other_id)
        if not (_endpoint_in(r.owner_id, owner_name) and _endpoint_in(r.other_id, other_name)):
            continue
        origin = _origin_ref(r)
        # 设定边随章收窄：来源章在口径点之后＝"还没发生"的剧情事实，不上图
        if scoped and origin:
            key = _ref_order_key(origin)
            if key is not None and key > cutoff:
                continue
        edges.append(
            {
                "owner_id": r.owner_id,
                "other_id": r.other_id,
                "owner_name": owner_name,
                "other_name": other_name,
                "rel_type": r.rel_type,
                "stance": r.stance,
                "note": r.note,
                "origin_chapter": origin,
                "origin_chapter_id": r.origin_chapter_id
                or chapter_ids_by_ref.get(r.ch_ref),
            }
        )
    nodes = [
        {"id": c.id, "name": c.name, "role": c.role}
        for c in cards
        if _endpoint_in(c.id, c.name)
    ]
    payload: dict = {"nodes": nodes, "edges": edges}
    if scoped:
        payload["cast_names"] = sorted(cast_names)
    return payload

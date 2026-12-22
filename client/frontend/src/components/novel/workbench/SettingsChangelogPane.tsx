/** 「设定」页签：本章变化（可编辑）＋截至本章（投影，只读）。
 *  数据源：本章出场引用行的 state_change（archive-reconcile 落点）＋
 *  出场角色的关系（dossier 累计态，已按章截点）＋书级设定条目（world history/
 *  factions/extra，origin=章 ref，按章序过滤到当前章）。 */
import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { chapterNoOf } from "@/lib/chapterRef";
import { dossierApi } from "@/lib/dossierApi";

interface CastRow {
  character_name: string;
  character_id: string | null;
  state_change: string;
}

interface RelationRow {
  owner: string;
  other: string;
  rel_type: string;
  change_note: string;
  ref: string;
}

/** 书级设定条目（world v2：history/extra=(key,value)；factions=name/note） */
interface LoreRow {
  label: string;
  value: string;
  origin: string; // 章 ref（vol-N-ch-M）或空（开书）
}

export function SettingsChangelogPane({
  projectId,
  chapterRef,
}: {
  projectId: string;
  chapterRef: string;
}) {
  const [cast, setCast] = useState<CastRow[]>([]);
  const [relations, setRelations] = useState<RelationRow[]>([]);
  const [lore, setLore] = useState<LoreRow[]>([]);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const ch = (await api.get(
          `/novels/${projectId}/chapters/${chapterRef}`,
        )) as {
          stale?: boolean;
          outline?: {
            characters?: string[];
            character_states?: Array<{ name?: string; state_change?: string }>;
          };
        };
        if (!cancelled) setStale(!!ch.stale);
        // 契约：characters=名字 string[]；状态变化在 character_states（仅非空条目），按名字对齐
        const stateByName = new Map(
          (ch.outline?.character_states ?? []).map((s) => [
            (s?.name ?? "").trim(),
            s?.state_change ?? "",
          ]),
        );
        const rows: CastRow[] = (ch.outline?.characters ?? [])
          .map((name) => (name ?? "").trim())
          .filter(Boolean)
          .map((name) => ({
            character_name: name,
            character_id: null,
            state_change: stateByName.get(name) ?? "",
          }));
        setCast(rows);
        if (!cancelled) setError(null);
      } catch {
        if (!cancelled) setError("本章数据加载失败");
      }
    })();
    return () => {
      cancelled = true;
    };
    // outlineCharacters 只作首帧兜底，避免轮询重置
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, chapterRef]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        // 「截至本章」关系投影与写章消费同一折叠单源（story_state_upto）。
        // 用书级 dossier preview，而不是角色卡关系图（两者不是同一份数据）。
        const preview = await dossierApi.preview(projectId, chapterRef);
        const rows = (preview.domains?.relations ?? [])
          .map((row) => ({
            owner: String(row.owner ?? ""),
            other: String(row.other ?? ""),
            rel_type: String(row.rel_type ?? ""),
            change_note: String(row.change_note ?? ""),
            ref: String(row.ref ?? ""),
          }))
          .filter((row) => row.owner || row.other);
        if (!cancelled) setRelations(rows);
      } catch {
        if (!cancelled) setRelations([]);
      }
      try {
        const world = (await api.get(`/novels/${projectId}/settings/world`)) as {
          history?: Array<{ key?: string; value?: string; origin?: string }>;
          factions?: Array<{ name?: string; note?: string; origin?: string }>;
          extra?: Array<{ key?: string; value?: string; origin?: string }>;
        };
        const rows: LoreRow[] = [];
        for (const e of world.factions ?? []) {
          if (e?.name) rows.push({ label: e.name, value: e.note ?? "", origin: e.origin ?? "" });
        }
        for (const set of [world.history ?? [], world.extra ?? []]) {
          for (const e of set) {
            if (e?.key) rows.push({ label: e.key, value: e.value ?? "", origin: e.origin ?? "" });
          }
        }
        if (!cancelled) setLore(rows);
      } catch {
        /* 世界设定读取失败不阻断其余投影 */
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [projectId, chapterRef]);

  const chapterNo = useMemo(() => {
    return chapterNoOf(chapterRef);
  }, [chapterRef]);

  const originName = (ref: string): string | null => {
    if (!ref) return null;
    const n = chapterNoOf(ref);
    return n ? `第 ${n} 章` : ref;
  };

  const hasChanges = cast.some((c) => c.state_change) || relations.length > 0;

  // 截至本章：来源章 ≤ 本章的书级设定条目（origin 为章 ref；空=开书，恒显示）
  const loreUntil = useMemo(
    () =>
      lore.filter((e) => {
        if (!e.origin) return true;
        const n = chapterNoOf(e.origin);
        return n ? n <= chapterNo : true; // 旧格式/解析不了：保守显示
      }),
    [lore, chapterNo],
  );

  const loreOriginLabel = (origin: string): string => {
    if (!origin) return "开书";
    const n = chapterNoOf(origin);
    return n ? `第 ${n} 章` : origin;
  };

  if (error) return <p className="vempty">{error}</p>;

  return (
    <div className="settings-changelog" data-od-id="settings-changelog">
      {stale && (
        <p className="sc-stale" data-testid="ch-stale-note">
          基于旧设定：本章在上游章节重写之前写成，设定变化以上面「截至本章」投影为准。
        </p>
      )}
      <p className="seg-title">本章变化</p>
      {cast.length === 0 && <p className="vempty">本章还没有出场角色。</p>}
      {cast.map((c) => (
        <div className="change-row" key={c.character_name + c.character_id}>
          <span className="who">{c.character_name}</span>
          <span className="what">
            {c.state_change || "（暂无状态变化）"}
          </span>
        </div>
      ))}

      <p className="seg-title">截至本章的关系变化</p>
      {relations.length === 0 && (
        <p className="vempty">还没有随章节积累的关系变化。</p>
      )}
      {relations.map((r, i) => (
        <div className="change-row" key={`${r.owner}-${r.other}-${i}`}>
          <span className="who">
            {r.owner} ↔ {r.other}
          </span>
          <span className="what">
            {r.rel_type}
            {r.change_note ? `（${r.change_note}）` : ""}
          </span>
          <span className="origin">{originName(r.ref) ?? "开书"}</span>
        </div>
      ))}

      <p className="seg-title">截至本章的设定条目</p>
      {loreUntil.length === 0 && (
        <p className="vempty">还没有随章节积累的设定条目。</p>
      )}
      {loreUntil.map((e, i) => (
        <div className="change-row" key={`${e.label}-${i}`}>
          <span className="who">{e.label}</span>
          <span className="what">{e.value}</span>
          <span className="origin">{loreOriginLabel(e.origin)}</span>
        </div>
      ))}

      <p className="foot-note">
        以上内容会作为本章及之后章节的写作参考；世界设定的完整维护请见「设定 · 世界」。
      </p>
    </div>
  );
}

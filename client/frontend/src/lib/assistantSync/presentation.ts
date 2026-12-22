/**
 * 用户动作成功后的页面表现层（presentation）。
 *
 * 业务事实只由 Host receipt / write.effect 决定；这里只把采用结果翻译成
 * 「语义目标 → 页面展示动作」。目标来自服务端 target_key（例如
 * `genre.core_promise` / `world.stage` / `chapter:vol-1-ch-3`），由页面注册的
 * presenter 消费。该层不是 Agent 工具权限，也不写库。
 */

export type PresentationDomain = "settings" | "chapters" | "volumes";

export interface PresentationEffect {
  /** 服务端 artifact/effect 的稳定语义目标，不依赖 DOM selector。 */
  target: string;
  value: unknown;
  label?: string;
  domain: PresentationDomain;
}

export interface ArtifactPresentationSource {
  kind: string;
  payload: unknown;
  /** 服务端 artifact.target_key；旧数据缺失时才走形状回退。 */
  targetKey?: string | null;
}

export interface PresentationPorts {
  streamSettingsField?: (
    stype: string,
    field: string,
    value: unknown,
    label?: string,
    auto?: boolean,
  ) => Promise<string | null>;
  streamStyleFields?: (fields: Record<string, unknown>) => Promise<string | null>;
  streamChapterFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
  streamVolumeFields?: (
    ref: string,
    fields: Record<string, unknown>,
    auto?: boolean,
  ) => Promise<string | null>;
}

export interface PresentationRegistry {
  /** prefix=true 时一条注册覆盖一端（如 chapter:），精确目标优先。 */
  register(
    target: string,
    handler: (effect: PresentationEffect) => Promise<unknown> | unknown,
    options?: { prefix?: boolean },
  ): () => void;
  play(effect: PresentationEffect): Promise<boolean>;
}

/** 采纳成功但目标页暂时不可见时的待播队列；目标注册回来补播一次。 */
export interface PendingPresentationQueue {
  play(effect: PresentationEffect): Promise<boolean>;
  replay(): Promise<void>;
  pendingCount(): number;
  clear(): void;
}

export function createPendingPresentationQueue(
  play: (effect: PresentationEffect) => Promise<boolean>,
  isVisible: (target: string) => boolean,
): PendingPresentationQueue {
  let pending: PresentationEffect[] = [];
  let replaying = false;
  let playTicket = 0;
  const latestTicket = new Map<string, number>();
  return {
    async play(effect) {
      const ticket = ++playTicket;
      latestTicket.set(effect.target, ticket);
      const played = await play(effect);
      // 同目标只认最新一次采纳：旧请求即使更晚返回也不能覆盖/补播新值。
      if (latestTicket.get(effect.target) !== ticket) return played;
      pending = pending.filter((item) => item.target !== effect.target);
      if (!played && !isVisible(effect.target)) {
        pending.push(effect);
      }
      return played;
    },
    async replay() {
      if (replaying || pending.length === 0) return;
      replaying = true;
      try {
        const snapshot = [...pending];
        for (const effect of snapshot) {
          // pending 可能在上一轮 await 期间被新采纳替换；只处理仍是最新的条目。
          if (!pending.includes(effect) || !isVisible(effect.target)) continue;
          const played = await play(effect).catch(() => false);
          if (played) pending = pending.filter((item) => item !== effect);
        }
      } finally {
        replaying = false;
      }
    },
    pendingCount() {
      return pending.length;
    },
    clear() {
      pending = [];
    },
  };
}

const WORLD_TOPIC_TO_KEY: Record<string, string> = {
  世界舞台: "stage",
  力量体系: "power",
  力量的代价: "cost",
  历史与旧账: "history",
  势力: "factions",
  世界铁律: "constraints",
  更多世界细节: "extra",
  舞台: "stage",
  力量: "power",
  代价: "cost",
  历史: "history",
  铁律: "constraints",
  细节: "extra",
  stage: "stage",
  power: "power",
  cost: "cost",
  history: "history",
  factions: "factions",
  constraints: "constraints",
  extra: "extra",
};
const WORLD_ENTRY_KEYS = new Set(["history", "factions", "constraints", "extra"]);

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function collectStyleDraftFields(payload: Record<string, unknown>): Record<string, unknown> {
  const keep = asRecord(payload.keep);
  const out: Record<string, unknown> = {};
  const role = String(payload.role ?? "").trim();
  if (!keep.role && role) out.role = role;
  const rules = Array.isArray(payload.rules)
    ? (payload.rules as unknown[]).map(String).filter((x) => x.trim())
    : [];
  if (!keep.rules && rules.length) out.rules = rules;
  const craft = Array.isArray(payload.craft)
    ? (payload.craft as unknown[]).map(String).filter((x) => x.trim())
    : [];
  if (!keep.craft && craft.length) out.craft = craft.slice(0, 8);
  const banned = Array.isArray(payload.banned)
    ? (payload.banned as unknown[]).map(String).filter((x) => x.trim())
    : [];
  if (banned.length) out.banned = banned;
  const tics = Array.isArray(payload.tics) ? payload.tics : [];
  if (tics.length) out.tics = tics;
  const samples = Array.isArray(payload.samples)
    ? (payload.samples as unknown[]).map(String).filter((x) => x.trim())
    : [];
  if (samples.length) out.styleSamples = samples;
  return out;
}

function targetFromLegacyShape(
  source: ArtifactPresentationSource,
): { target: string; domain: PresentationDomain } | null {
  const payload = asRecord(source.payload);
  if (source.kind === "style_draft") {
    return { target: "style", domain: "settings" };
  }
  if (payload.character_draft != null) {
    return { target: "character:draft", domain: "settings" };
  }
  if (
    source.kind === "text" &&
    typeof payload.draft === "object" &&
    payload.draft !== null &&
    payload.vol_no != null
  ) {
    return { target: `volume:vol-${String(payload.vol_no)}`, domain: "volumes" };
  }
  if (source.kind === "text" && payload.chapter_ref != null && payload.fills != null) {
    return {
      target: `chapter:${String(payload.chapter_ref)}`,
      domain: "chapters",
    };
  }
  if (source.kind === "text" && payload.topic != null && payload.draft != null) {
    const topic = String(payload.topic ?? "");
    const key = WORLD_TOPIC_TO_KEY[topic] ?? topic;
    return { target: `world.${key}`, domain: "settings" };
  }
  if (
    source.kind === "text" &&
    payload.stype === "story" &&
    payload.field === "synopsis" &&
    Array.isArray(payload.candidates) &&
    payload.value == null
  ) {
    return { target: "story.synopsis", domain: "settings" };
  }
  if (
    source.kind === "text" &&
    payload.stype != null &&
    payload.field != null &&
    payload.value != null
  ) {
    return {
      target: `${String(payload.stype)}.${String(payload.field)}`,
      domain: "settings",
    };
  }
  return null;
}

/** artifact → 语义目标与展示值；没有目标时返回 null（不伪造动画）。 */
export function presentationEffectForAdoptedArtifact(
  source: ArtifactPresentationSource,
  introPick = 0,
): PresentationEffect | null {
  const payload = asRecord(source.payload);
  const known = source.targetKey
    ? null
    : targetFromLegacyShape(source);
  const target = String(source.targetKey || known?.target || "");
  if (!target) return null;
  const domain: PresentationDomain = target.startsWith("chapter:")
    ? "chapters"
    : target.startsWith("volume:")
      ? "volumes"
      : "settings";
  const label = String(payload.label ?? payload.topic ?? "");

  if (target.startsWith("chapter:")) {
    const ref = target.slice("chapter:".length);
    const fields: Record<string, unknown> = { ...asRecord(payload.fills) };
    if ("changes" in fields) {
      fields.required_changes = fields.changes;
      delete fields.changes;
    }
    if ("mood" in fields) {
      fields.primary_mood = fields.mood;
      delete fields.mood;
    }
    return Object.keys(fields).length
      ? { target, value: fields, label, domain }
      : null;
  }
  if (target.startsWith("volume:")) {
    const draft = asRecord(payload.draft);
    const fields: Record<string, unknown> = {
      ...draft,
      title: draft.title ?? draft.name,
      core_conflict: draft.core_conflict ?? draft.conflict,
    };
    delete fields.name;
    delete fields.conflict;
    return Object.keys(fields).length ? { target, value: fields, label, domain } : null;
  }
  if (target.startsWith("character:")) {
    const value = payload.character_bootstrap
      ? payload.character_draft ?? payload.value
      : payload.character_draft ?? payload.value;
    return {
      target,
      value,
      label,
      domain,
    };
  }
  if (target === "style") {
    const fields = collectStyleDraftFields(payload);
    return Object.keys(fields).length ? { target, value: fields, label, domain } : null;
  }
  if (target === "story.synopsis" && Array.isArray(payload.candidates)) {
    const candidates = payload.candidates as Array<Record<string, unknown>>;
    const picked = candidates[introPick] ?? candidates[0];
    const synopsis = String(picked?.synopsis ?? "").trim();
    return synopsis
      ? {
          target,
          value: synopsis,
          label: String(picked?.label ?? label),
          domain,
        }
      : null;
  }
  if (target.startsWith("world.")) {
    const key = target.slice("world.".length);
    const value = WORLD_ENTRY_KEYS.has(key) ? payload.value : payload.draft;
    return value == null ? null : { target, value, label, domain };
  }
  if (target.includes(".")) {
    const value = payload.value;
    return value == null ? null : { target, value, label, domain };
  }
  return null;
}

export function presentationDomainForArtifact(
  source: ArtifactPresentationSource,
): PresentationDomain {
  return (
    presentationEffectForAdoptedArtifact(source)?.domain ??
    targetFromLegacyShape(source)?.domain ??
    "chapters"
  );
}

export function createPresentationRegistry(ports: PresentationPorts): PresentationRegistry {
  const exact = new Map<
    string,
    (effect: PresentationEffect) => Promise<unknown> | unknown
  >();
  const prefixes: Array<
    [string, (effect: PresentationEffect) => Promise<unknown> | unknown]
  > = [];
  const register = (
    target: string,
    handler: (effect: PresentationEffect) => Promise<unknown> | unknown,
    options: { prefix?: boolean } = {},
  ): (() => void) => {
    if (options.prefix) {
      prefixes.push([target, handler]);
      prefixes.sort((a, b) => b[0].length - a[0].length);
      return () => {
        const index = prefixes.findIndex(
          (entry) => entry[0] === target && entry[1] === handler,
        );
        if (index >= 0) prefixes.splice(index, 1);
      };
    }
    exact.set(target, handler);
    return () => {
      if (exact.get(target) === handler) exact.delete(target);
    };
  };

  const dispatchSettings = async (effect: PresentationEffect) => {
    if (!ports.streamSettingsField) return null;
    const dot = effect.target.indexOf(".");
    if (dot <= 0) return null;
    const stype = effect.target.slice(0, dot);
    const field = effect.target.slice(dot + 1);
    return await ports.streamSettingsField?.(
      stype,
      field,
      effect.value,
      effect.label,
    );
  };
  register("chapter:", async (effect) => {
    if (!ports.streamChapterFields) return null;
    const ref = effect.target.slice("chapter:".length);
    return await ports.streamChapterFields?.(
      ref,
      asRecord(effect.value),
    );
  }, { prefix: true });
  register("volume:", async (effect) => {
    if (!ports.streamVolumeFields) return null;
    const ref = effect.target.slice("volume:".length);
    return await ports.streamVolumeFields?.(
      ref,
      asRecord(effect.value),
    );
  }, { prefix: true });
  register("character:", async (effect) => {
    if (!ports.streamSettingsField) return null;
    return await ports.streamSettingsField?.(
      "chars",
      "draft",
      effect.value,
      effect.label,
    );
  }, { prefix: true });
  register("style", async (effect) => {
    if (!ports.streamStyleFields) return null;
    return await ports.streamStyleFields?.(asRecord(effect.value));
  });
  for (const prefix of ["genre.", "story.", "world."]) {
    register(prefix, dispatchSettings, { prefix: true });
  }

  return {
    register,
    async play(effect) {
      const handler =
        exact.get(effect.target) ??
        prefixes.find(([prefix]) => effect.target.startsWith(prefix))?.[1];
      if (!handler) return false;
      try {
        return (await handler(effect)) !== null;
      } catch {
        // 表现失败不回滚/不冒充业务写入失败；Host receipt 才是事实源。
        return false;
      }
    },
  };
}

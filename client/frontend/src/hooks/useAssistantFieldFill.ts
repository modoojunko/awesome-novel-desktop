// useAssistantFieldFill——服务端写入成功后的可见呈现 hook（c-agent-visible-page-fill）。
// 页面只提供 read/write 与字段 spec；本 hook 负责 ensureVisible →
// 逐字/逐项/滑动 → 写最终值 → announce。服务端是唯一写入，hook 不保存、
// 不登记会再次写回的本地撤销回执；4.2/4.4 本地草稿快照仍由本 hook 捕获。

import { useCallback, useEffect, useRef } from "react";
import {
  adoptRefreshDraftSnapshots,
  clearLocalDraftSnapshotsForOwner,
  pushLocalDraftSnapshot,
  registerLocalDraftApplier,
  registerLocalDraftCapture,
} from "@/lib/localDraftSnapshots";
import {
  FieldFillSpec,
  FillAbortedError,
  animateNumber,
  announce,
  ensureVisible,
  flashField,
  prefersReducedMotion,
  revealList,
  streamText,
  whenCompositionEnds,
} from "@/lib/assistantFill";

export interface AssistantFieldFillOptions {
  specs: Record<string, FieldFillSpec>;
  /** 读当前表单值（必须走 ref，避免闭包旧值）。 */
  read: () => Record<string, unknown>;
  /** 写单个/多个字段到表单 state + ref（同步）。 */
  write: (patch: Record<string, unknown>) => void;
  /** 目标控件定位；默认 [data-ai-field="<field>"]。 */
  resolveElement?: (field: string) => Element | null;
  /** 切换书/章/卷时 abort 在途动画并让旧 generation 的呈现失败（缺省不重置）。 */
  resetKey?: string;
  /** 该字段当前是否有未保存本地编辑（覆盖前据此决定是否快照）。 */
  isFieldDirty?: (field: string) => boolean;
}

export interface ApplyMeta {
  label?: string;
  receipt: string;
  announce?: string;
}

export class FieldNotVisibleError extends Error {
  constructor(field: string) {
    super(`field not visible: ${field}`);
    this.name = "FieldNotVisibleError";
  }
}

function defaultResolve(field: string): Element | null {
  if (typeof document === "undefined") return null;
  return document.querySelector(`[data-ai-field="${field}"]`);
}

let nextDraftOwnerId = 0;

export function useAssistantFieldFill(options: AssistantFieldFillOptions) {
  const specsRef = useRef(options.specs);
  const readRef = useRef(options.read);
  const writeRef = useRef(options.write);
  const resolveRef = useRef(options.resolveElement ?? defaultResolve);
  const dirtyRef = useRef(options.isFieldDirty);
  const resetKeyRef = useRef(options.resetKey);
  resetKeyRef.current = options.resetKey;
  const ownerIdRef = useRef<string | null>(null);
  if (!ownerIdRef.current) {
    nextDraftOwnerId += 1;
    ownerIdRef.current = `assistant-fill-${nextDraftOwnerId}`;
  }
  const ownerId = ownerIdRef.current;
  specsRef.current = options.specs;
  readRef.current = options.read;
  writeRef.current = options.write;
  resolveRef.current = options.resolveElement ?? defaultResolve;
  dirtyRef.current = options.isFieldDirty;

  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const generationRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    // 页面卸载/切页/切书：本地草稿快照和“载入我的未保存草稿”立即消失。
    // dev StrictMode 会在挂载后立刻 cleanup 再重跑 effect；同步 clear 会把刚
    // adopt 的刷新快照删掉。延到微任务，若已重新挂载（mountedRef=true）则保留。
    return () => {
      queueMicrotask(() => {
        if (!mountedRef.current) clearLocalDraftSnapshotsForOwner(ownerId);
      });
    };
  }, [ownerId]);

  const appliedResetKeyRef = useRef(options.resetKey);
  useEffect(() => {
    // 首挂载沿用新 owner（无旧草稿）；只有 resetKey 真的变了才清旧页快照。
    // StrictMode 会重复 setup 同一个 resetKey，那一次不能清掉刚 adopt 的快照。
    if (appliedResetKeyRef.current !== options.resetKey) {
      appliedResetKeyRef.current = options.resetKey;
      clearLocalDraftSnapshotsForOwner(ownerId);
    }
    generationRef.current += 1;
    abortRef.current?.abort();
  }, [options.resetKey, ownerId]);

  useEffect(() => {
    // 4.4：undo_effect 前宿主可调用 capture：读所有当前 dirty 字段，restore 只
    // write 回表单、不 save。hook 卸载/切页后注册随 cleanup 删除。
    const offCapture = registerLocalDraftCapture(ownerId, (label) => {
      const current = readRef.current();
      const dirtyFields = Object.keys(specsRef.current).filter(
        (field) => dirtyRef.current?.(field) === true,
      );
      if (dirtyFields.length === 0) return null;
      const values: Record<string, unknown> = {};
      for (const field of dirtyFields) {
        const value = current[field];
        values[field] = value && typeof value === "object"
          ? (JSON.parse(JSON.stringify(value)) as unknown)
          : value;
      }
      return {
        fields: dirtyFields,
        values,
        scope: String(resetKeyRef.current ?? ""),
        restore: () => {
          if (mountedRef.current) writeRef.current(values);
        },
      };
    });
    const offApplier = registerLocalDraftApplier(ownerId, {
      fields: Object.keys(specsRef.current),
      writeValues: (values) => {
        if (mountedRef.current) writeRef.current(values);
      },
    });
    // 4.2：DataEnter 刷新重挂后，新的 hook 实例接管 detached snapshot。
    adoptRefreshDraftSnapshots(ownerId, Object.keys(specsRef.current));
    return () => {
      offCapture();
      offApplier();
    };
  }, [ownerId]);

  const runApply = useCallback(
    async (patch: Record<string, unknown>, meta: ApplyMeta): Promise<string> => {
      const generationAtStart = generationRef.current;
      // IME 组合输入期间不启动逐字动画（先完成组合或取消），避免吞字。
      await whenCompositionEnds();
      if (!mountedRef.current || generationAtStart !== generationRef.current) {
        throw new FillAbortedError();
      }
      const specs = specsRef.current;
      const fields = Object.keys(patch).filter((field) => specs[field]);
      if (fields.length === 0) {
        throw new Error("没有可写入的字段");
      }
      // 可见性：折叠先展开、视口外先滚入；仍不可见按不可见回退（调用方 catch）
      const fillFields: string[] = [];
      const dirtyFields: string[] = [];
      for (const field of fields) {
        const el = resolveRef.current(field);
        const dirty = dirtyRef.current?.(field) === true;
        if (!ensureVisible(el)) throw new FieldNotVisibleError(field);
        fillFields.push(field);
        if (dirty) dirtyFields.push(field);
      }
      const effectivePatch = Object.fromEntries(
        fillFields.map((field) => [field, patch[field]]),
      ) as Record<string, unknown>;
      // 填入期间锁成 readOnly（不是 disabled）：期间作家敲的字不会被最后一帧吞掉。
      const locks: Array<{ el: HTMLInputElement | HTMLTextAreaElement; readOnly: boolean }> = [];
      for (const field of fillFields) {
        const root = resolveRef.current(field);
        if (!root) continue;
        const controls: Array<HTMLInputElement | HTMLTextAreaElement> = [];
        if (root instanceof HTMLInputElement || root instanceof HTMLTextAreaElement) {
          controls.push(root);
        }
        root.querySelectorAll("input, textarea").forEach((node) => {
          if (node instanceof HTMLInputElement || node instanceof HTMLTextAreaElement) {
            controls.push(node);
          }
        });
        for (const control of controls) {
          if (control.readOnly) continue;
          control.readOnly = true;
          locks.push({ el: control, readOnly: false });
        }
      }
      const unlock = () => {
        for (const { el, readOnly } of locks) el.readOnly = readOnly;
      };
      const before: Record<string, unknown> = {};
      for (const field of fillFields) before[field] = readRef.current()[field];
      // 4.2/4.4：在任何表单写入/保存发生之前，把将被替换的 local dirty 值
      // 捕获到仅内存的页面挂载期快照（不落 localStorage/server/queue/backup）。
      const dirtyBefore: Record<string, unknown> = {};
      for (const field of dirtyFields) {
        const value = before[field];
        dirtyBefore[field] = value && typeof value === "object"
          ? (JSON.parse(JSON.stringify(value)) as unknown)
          : value;
      }
      if (dirtyFields.length > 0) {
        const label = meta.label?.trim() || dirtyFields.join("、");
        pushLocalDraftSnapshot({
          ownerId,
          fields: dirtyFields,
          prompt: `助手已更新「${label}」。你没保存的草稿已在本页保留。`,
          // 只回表单、不保存：restore 只写 writeRef（不调 saveFields / API）。
          restore: () => {
            if (mountedRef.current) writeRef.current(dirtyBefore);
          },
        });
      }

      const generation = generationAtStart;
      const controller = new AbortController();
      abortRef.current?.abort();
      abortRef.current = controller;
      const signal = controller.signal;
      const receiptText = meta.receipt;

      try {
        for (const field of fillFields) {
          if (!mountedRef.current) throw new FillAbortedError();
          const spec = specs[field];
          const value = patch[field];
          if (spec.kind === "text") {
            const text = String(value ?? "").slice(0, spec.maxLen ?? Number.MAX_SAFE_INTEGER);
            await streamText(text, (partial) => writeRef.current({ [field]: partial }), { signal });
          } else if (spec.kind === "list" || spec.kind === "rows") {
            const list = Array.isArray(value) ? value : [];
            await revealList(list, (partial) => writeRef.current({ [field]: partial }), { signal });
          } else if (spec.kind === "number") {
            const from = Number(before[field] ?? 0);
            const to = Number(value ?? 0);
            await animateNumber(from, to, (n) => writeRef.current({ [field]: n }), { signal });
          } else {
            writeRef.current({ [field]: value });
          }
          flashField(resolveRef.current(field));
        }

        if (!mountedRef.current || generation !== generationRef.current) {
          throw new FillAbortedError();
        }
        // 动画后写最终值（逐项/逐字最后一步可能不是精确终态）；本次实际
        // 填入的字段已在写前快照 dirty 值，这里只做可见呈现，不保存。
        writeRef.current(effectivePatch);
        announce(meta.announce ?? receiptText);
        return receiptText;
      } finally {
        unlock();
      }
    },
    [],
  );

  // 4.1：服务端是唯一写入；这里只做可见呈现和草稿快照，不再排队保存。
  // resetKey 变化仍由 generation/abortRef 取消在途动画；新调用直接呈现。
  return { applyPatchVisible: runApply, reducedMotion: prefersReducedMotion() };
}

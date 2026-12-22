/**
 * assistant-conversation-timeline：页面 ↔ 助手 host 的唯一桥接。
 *
 * SettingsView 的 `set:<panel>` 面板与 ChapterWorkspace/ProsePane/VolumeWorkspace
 * 的 `ch:<tab>`/`vol` 页面不再把十几个页面专属回调逐个 prop 塞给 Aui2Dock；
 * 当前页面通过 context 暴露一个 bridge，Aui2Dock 只读取 active bridge。
 * bridge 不保存消息/run 卡片镜像，也不是第二个事实源。
 */
import { createContext, useContext, type ReactNode } from "react";
import type { ChatPageScope } from "../chatRegistry";
import type { VisibleFieldRegistry } from "../visibleFieldRegistry";
import type { PresentationEffect } from "./presentation";
import type { DataDomain } from "../dataBus";

export interface AssistantPageEffect {
  action: string;
  domain: string;
  target?: string;
}

/** 瞬态 assistant.effect(domain 刷新) → 数据总线域；非刷新/未知域不触发。 */
export function dataDomainForAssistantEffect(
  effect: Pick<AssistantPageEffect, "action" | "domain">,
): DataDomain | null {
  if (effect.action !== "refresh") return null;
  switch (effect.domain) {
    case "volumes":
    case "chapters":
    case "settings":
    case "kb":
      return effect.domain;
    default:
      return null;
  }
}

export interface AssistantPageInputContext {
  pageUnsaved?: string[];
  /** 仅章视图/editor 挂载时提供；发送时读取，不缓存。 */
  proseText?: string;
}

export interface AssistantPresentationPorts {
  /** 用户点击后由页面注册的语义目标 presenter 播放；不是 Agent 工具。 */
  play?: (effect: PresentationEffect) => Promise<boolean>;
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

export interface AssistantPageBridge {
  page: string;
  scope: ChatPageScope;
  readInputContext(): AssistantPageInputContext;
  /** 面板「让助手办」/autoAsk：只走既有 submit 命令链。 */
  ask(message: string): void;
  /** 既有页面 action 分派（权限、脏页守卫归页面）。 */
  openAction(action: string): void;
  autoAsk?: { seq: number; message: string };
  hostNotice?: { seq: number; message: string };
  onEffects?: (effects: AssistantPageEffect[]) => void;
  onEffect?: (effect: AssistantPageEffect) => void;
  presentation: AssistantPresentationPorts;
  /** 当前页面/面板可呈现的字段目标；离开即注销。 */
  visibleRegistry?: VisibleFieldRegistry;
}

const AssistantPageBridgeContext = createContext<AssistantPageBridge | null>(null);

export function AssistantPageBridgeProvider({
  value,
  children,
}: {
  value: AssistantPageBridge;
  children: ReactNode;
}) {
  return (
    <AssistantPageBridgeContext.Provider value={value}>
      {children}
    </AssistantPageBridgeContext.Provider>
  );
}

export function useAssistantPageBridge(): AssistantPageBridge | null {
  return useContext(AssistantPageBridgeContext);
}

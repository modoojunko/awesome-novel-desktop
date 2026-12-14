// 圈字段（c-agent-field-point）：共享 reveal helper 行为＋OgPane 查看态圈点锚。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";

import { revealAndFlashField } from "@/lib/fieldFocus";
import OgPane from "@/components/novel/workbench/OgPane";
import { EMPTY_OG_FORM } from "@/components/novel/workbench/chapterForm";

describe("revealAndFlashField（圈字段共享 helper）", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    document.body.innerHTML = "";
  });

  it("元素为空返回 false，不抛错", () => {
    expect(revealAndFlashField(null)).toBe(false);
    expect(revealAndFlashField(undefined)).toBe(false);
  });

  it("收起的 <details> 先展开，再挂闪动类，超时摘除", () => {
    document.body.innerHTML = `
      <details><summary>组</summary>
        <div class="field" id="wf-x"><input id="wf-x-input"/></div>
      </details>`;
    const el = document.getElementById("wf-x")!;
    const details = el.closest("details")!;
    details.open = false;

    expect(revealAndFlashField(el)).toBe(true);
    expect(details.open).toBe(true);
    expect(el.classList.contains("ai-field-flash")).toBe(true);

    vi.advanceTimersByTime(2500);
    expect(el.classList.contains("ai-field-flash")).toBe(false);
  });

  it("展开着的 details 不动；同格连闪先摘旧类再挂新类", () => {
    document.body.innerHTML = `
      <details open><summary>组</summary><div id="wf-y"></div></details>`;
    const el = document.getElementById("wf-y")!;
    expect(revealAndFlashField(el)).toBe(true);
    expect(el.classList.contains("ai-field-flash")).toBe(true);
    // 连点：remove→重排→add，类仍在且计时器重挂
    expect(revealAndFlashField(el)).toBe(true);
    vi.advanceTimersByTime(2500);
    expect(el.classList.contains("ai-field-flash")).toBe(false);
  });
});

describe("OgPane 查看态圈点锚（data-ai-field）", () => {
  function Host({ editing = false }: { editing?: boolean }) {
    const [form] = useState({ ...EMPTY_OG_FORM });
    return (
      <OgPane
        form={form}
        label="第1章 · 锚点"
        editing={editing}
        onPatch={() => {}}
        gaps={[]}
        confirmed={false}
        saving={false}
        onStartEdit={() => {}}
        onCancelEdit={() => {}}
        onGapClick={() => {}}
        onSaveDraft={() => {}}
        onConfirm={() => {}}
        onGoWrite={() => {}}
      />
    );
  }

  it("查看态 12 个注册字段格都有 data-ai-field（agent 圈字段落点）", () => {
    render(<Host editing={false} />);
    for (const key of [
      "summary", "characters", "challenge", "plot_stage",
      "must_resolve", "must_hold", "required_changes", "prohibitions",
      "primary_mood", "ladder_exit", "word_target", "plot_items",
    ]) {
      expect(
        document.querySelector(`[data-ai-field="${key}"]`),
        key,
      ).not.toBeNull();
    }
  });

  it("圈中查看态整行不误伤别的格", () => {
    render(<Host editing={false} />);
    const row = document.querySelector('[data-ai-field="must_resolve"]');
    expect(row?.classList.contains("fro")).toBe(true);
    expect(row?.textContent).toContain("必须在本章回收");
    fireEvent.click(row!);
    expect(row?.classList.contains("ai-field-flash")).toBe(false); // 点击本身不闪
  });
});

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import LegacyMigrateModal from "@/components/LegacyMigrateModal";
import type { LegacyCandidate, QuarantinedLibrary } from "@/hooks/useLegacyDb";

/** 清理清单 UI 与只读隔离件清单（c-db-per-version，UP-12 前端半）。
 *
 * 覆盖：单候选「一次确认」自动预演；结果页清理入口的**两态**（全部成功才出现）；
 * 待删清单渲染与两段确认；不可读隔离件的只读清单。 */

const getMock = vi.fn();
const postMock = vi.fn();
vi.mock("@/lib/api", () => ({
  api: {
    get: (...a: unknown[]) => getMock(...a),
    post: (...a: unknown[]) => postMock(...a),
  },
}));
vi.mock("@/lib/toast", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() },
}));

const cand = (over: Partial<LegacyCandidate> = {}): LegacyCandidate => ({
  filename: "novel-v1.db",
  version: null,
  kind: "legacy",
  legacy_generation: 1,
  size_bytes: 2048,
  mtime: 1758500000,
  book_count: 2,
  unreadable: false,
  recommended: true,
  stamp: "s",
  suppressed: false,
  ...over,
});

const quarantined: QuarantinedLibrary[] = [
  { filename: "novel-v0.25.db.corrupt-20260922-1", size_bytes: 4096, mtime: 1758500000 },
];

const PREVIEW_OK = { code: 0, data: { v: 1, book_count_source: 2, tables_skipped: [] } };
const DONE_OK = {
  code: 0,
  data: {
    state: "done",
    report: {
      status: "ok",
      book_count_source: 2,
      book_count_migrated: 2,
      book_count_target_after: 2,
      fk_violations: [],
    },
  },
};

function routeApi(status: unknown = DONE_OK) {
  getMock.mockImplementation((url: string) => {
    if (url.includes("/status")) return Promise.resolve(status);
    if (url.includes("/retention")) {
      return Promise.resolve({
        code: 0,
        data: {
          keep: 2,
          items: [
            { filename: "novel-v0.20.db", book_count: 1, size_bytes: 20480, mtime: 1758400000 },
            { filename: "novel-v0.19.db", book_count: 3, size_bytes: 30720, mtime: 1758300000 },
          ],
        },
      });
    }
    return Promise.resolve({ code: 0, data: {} });
  });
  postMock.mockImplementation((url: string) => {
    if (url.includes("/preview")) return Promise.resolve(PREVIEW_OK);
    if (url.includes("/start")) return Promise.resolve({ code: 0, data: { state: "running" } });
    if (url.includes("/cleanup")) {
      return Promise.resolve({ code: 0, data: { deleted: ["novel-v0.20.db", "novel-v0.19.db"], refused: [] } });
    }
    return Promise.resolve({ code: 0, data: {} });
  });
}

async function renderToResult(report: Record<string, unknown>) {
  routeApi({ code: 0, data: { state: "done", report } });
  const onDone = vi.fn();
  render(
    <LegacyMigrateModal open candidates={[cand()]} quarantined={quarantined}
                        onClose={vi.fn()} onDone={onDone} />,
  );
  // 单候选＝一次确认：打开即预演（无需点「下一步」）
  const confirm = await screen.findByRole("button", { name: "立即迁移" });
  fireEvent.click(confirm);                     // 第二次点击：启动搬运
  await screen.findByText(/已迁移 \d+ 本书/, {}, { timeout: 5000 });
  return onDone;
}

describe("带回向导：清理清单与只读隔离件", () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("单候选打开即预演（一次确认路径）", async () => {
    routeApi();
    render(<LegacyMigrateModal open candidates={[cand()]} onClose={vi.fn()} onDone={vi.fn()} />);
    // 自动预演后直接停在预览步：主按钮可见，且未点过「下一步」
    expect(await screen.findByRole("button", { name: "立即迁移" })).toBeTruthy();
    await waitFor(() =>
      expect(postMock.mock.calls.some((c) => String(c[0]).includes("/preview"))).toBe(true),
    );
    expect(screen.queryByRole("button", { name: "下一步" })).toBeNull();
  });

  it("只读隔离件清单在发现步列出（不提供带回动作；多候选不走自动预演）", async () => {
    routeApi();
    render(
      <LegacyMigrateModal
        open
        candidates={[cand(), cand({ filename: "novel-v0.24.db", kind: "semver", version: "0.24",
                                    legacy_generation: null, book_count: 5 })]}
        quarantined={quarantined}
        onClose={vi.fn()}
        onDone={vi.fn()}
      />,
    );
    // 多候选：停在发现步（需手点「下一步」），隔离件以只读清单呈现
    expect(await screen.findByText("下一步")).toBeTruthy();
    expect(screen.getByText(/另有 1 份旧文件读不出来/)).toBeTruthy();
    expect(screen.getByText(/4 KB/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /带回.*读不出来|恢复.*读不出来/ })).toBeNull();
  });

  it("全部成功：结果页出现清理入口 → 清单 → 两段确认 → 调 cleanup", async () => {
    await renderToResult({
      status: "ok", book_count_source: 2, book_count_migrated: 2,
      book_count_target_after: 2, fk_violations: [],
    });
    const entry = await screen.findByRole("button", { name: /清理旧文件/ });
    fireEvent.click(entry);
    expect(await screen.findByText("1 本")).toBeTruthy();       // 后端给的书数
    expect(screen.getByText("3 本")).toBeTruthy();
    expect(screen.getByText(/删除不可撤销，已迁移的内容不受影响/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "删除这些旧文件" }));
    const finalBtn = screen.getByRole("button", { name: /确认删除/ });
    fireEvent.click(finalBtn);
    await waitFor(() => {
      const call = postMock.mock.calls.find((c) => String(c[0]).includes("/cleanup"));
      expect(call).toBeTruthy();
      expect((call![1] as { filenames: string[] }).filenames).toEqual([
        "novel-v0.20.db", "novel-v0.19.db",
      ]);
    });
  });

  it("整理区：链上带回候选给出归档出口（展开 → 确认 → 调 archive 端点）", async () => {
    routeApi();
    render(
      <LegacyMigrateModal
        open
        candidates={[
          cand({ chain_carried: true }),
          cand({ chain_carried: true, filename: "novel-v0.23.db", version: "0.23",
                 kind: "semver", legacy_generation: null, book_count: 5 }),
        ]}
        onClose={vi.fn()}
        onDone={vi.fn()}
      />,
    );
    // 双候选：停在发现步，手点「下一步」进预演再启动
    fireEvent.click(await screen.findByRole("button", { name: "下一步" }));
    fireEvent.click(await screen.findByRole("button", { name: "立即迁移" }));
    await screen.findByText(/已迁移 \d+ 本书/, {}, { timeout: 5000 });
    // 主出口展开 → 清单 → 确认 → POST /archive（判定单源在后端，前端只提交名字）
    fireEvent.click(await screen.findByTestId("tidy-open"));
    expect(screen.getByText(/都已经带过来了/)).toBeTruthy();
    fireEvent.click(screen.getByTestId("tidy-archive"));
    expect(screen.getByText(/只是移动到/)).toBeTruthy();
    fireEvent.click(screen.getByTestId("tidy-confirm"));
    await waitFor(() => {
      const call = postMock.mock.calls.find((c) => String(c[0]).includes("/archive"));
      expect(call).toBeTruthy();
      expect((call![1] as { filenames: string[] }).filenames).toEqual([
        "novel-v1.db", "novel-v0.23.db",
      ]);
    });
    // 归档后强制拉新候选快照（归档件退出清单）
    await waitFor(() => {
      expect(getMock.mock.calls.some((c) => String(c[0]).includes("/candidates"))).toBe(true);
    });
  });

  it("整理区：无链上带回候选时不出现，不吞删除出口", async () => {
    await renderToResult({
      status: "ok", book_count_source: 2, book_count_migrated: 2,
      book_count_target_after: 2, fk_violations: [],
    });
    expect(screen.queryByTestId("migrate-tidy")).toBeNull();
    expect(await screen.findByRole("button", { name: /清理旧文件/ })).toBeTruthy();
  });

  it("部分失败（有书没带回）：结果页不出现清理入口", async () => {
    await renderToResult({
      status: "ok", book_count_source: 5, book_count_migrated: 2,
      book_count_target_after: 2, fk_violations: [],
    });
    expect(screen.queryByRole("button", { name: /清理旧文件/ })).toBeNull();
  });

  it("迁移失败：给「导出诊断包」与稍后再迁说明；点击走诊断包端点", async () => {
    routeApi({ code: 0, data: { state: "done", report: { status: "error", reason: "迁移未完成" } } });
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, blob: async () => new Blob(["z"]) });
    vi.stubGlobal("fetch", fetchMock);
    Object.assign(URL, {
      createObjectURL: vi.fn(() => "blob:x"),
      revokeObjectURL: vi.fn(),
    });
    render(<LegacyMigrateModal open candidates={[cand()]} onClose={vi.fn()} onDone={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "立即迁移" }));
    await screen.findByText("迁移没有完成", {}, { timeout: 5000 });
    const btn = await screen.findByTestId("migrate-diagnostics", {}, { timeout: 5000 });
    expect(screen.getByText(/数据安全保留在旧文件/)).toBeTruthy();
    fireEvent.click(btn);
    await waitFor(() =>
      expect(String(fetchMock.mock.calls[0][0])).toContain("/db-migration/diagnostics"),
    );
  });

  it("未全部迁入：结果页给出稍后再迁说明与诊断包出口", async () => {
    await renderToResult({
      status: "ok", complete: false, book_count_source: 5, book_count_migrated: 2,
      book_count_target_after: 2, fk_violations: [],
    });
    expect(screen.getByText(/本次未全部迁入/)).toBeTruthy();
    expect(screen.getByTestId("migrate-diagnostics-result")).toBeTruthy();
  });

  it("有 FK 违规（部分失败）：结果页不出现清理入口", async () => {
    await renderToResult({
      status: "ok", book_count_source: 2, book_count_migrated: 2,
      book_count_source_after: 2, fk_violations: [{ table: "chapters" }],
    });
    expect(screen.queryByRole("button", { name: /清理旧文件/ })).toBeNull();
  });

  it("去书架看看（完整结果）＝确认即已阅：写回执已阅（c-carry-confirm-settle）", async () => {
    const onDone = await renderToResult({
      status: "ok", complete: true, book_count_source: 2, book_count_migrated: 2,
      book_count_target_after: 2, fk_violations: [],
    });
    expect(postMock.mock.calls.some((c) => String(c[0]).includes("/receipt-ack"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "去书架看看" }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    await waitFor(() =>
      expect(postMock.mock.calls.some(
        (c) => String(c[0]).includes("/receipt-ack")
          && (c[1] as { filename?: string })?.filename === "novel-v1.db",
      )).toBe(true),
    );
  });

  it("不完整结果的「去书架看看」不算已阅：不写回执（c-carry-confirm-settle）", async () => {
    const onDone = await renderToResult({
      status: "ok", complete: false, book_count_source: 5, book_count_migrated: 2,
      book_count_target_after: 2, fk_violations: [],
    });
    fireEvent.click(screen.getByRole("button", { name: "去书架看看" }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(postMock.mock.calls.some((c) => String(c[0]).includes("/receipt-ack"))).toBe(false);
  });

  it("清理区「备份一份」同口径：完整结果写回执已阅（c-carry-confirm-settle）", async () => {
    const onDone = await renderToResult({
      status: "ok", complete: true, book_count_source: 2, book_count_migrated: 2,
      book_count_target_after: 2, fk_violations: [],
    });
    fireEvent.click(await screen.findByRole("button", { name: /清理旧文件/ }));
    await screen.findByText(/删除不可撤销，已迁移的内容不受影响/); // 待删清单已展开
    fireEvent.click(screen.getByRole("button", { name: "备份一份" }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    await waitFor(() =>
      expect(postMock.mock.calls.some(
        (c) => String(c[0]).includes("/receipt-ack")
          && (c[1] as { filename?: string })?.filename === "novel-v1.db",
      )).toBe(true),
    );
  });
});

describe("1.5 本机旧版本数据 · 独立助手数据迁移区", () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
  });

  it("候选 suppressed/receipt_acked 仍常驻显示；重试在结果区走既有 /start，不加第四块/第二入口", async () => {
    routeApi({ code: 0, data: { state: "idle" } });
    const previous = getMock.getMockImplementation();
    getMock.mockImplementation((url: string, ...args: unknown[]) => {
      if (String(url).includes("/backup/db-migration/assistant")) {
        return Promise.resolve({
          code: 0,
          data: {
            state: "partial_failed",
            has_records: true,
            total: 1,
            latest: {
              id: "r-assistant-1",
              status: "partial_failed",
              conversation_count: 2,
              memory_count: 3,
              decision_count: 4,
              profile_count: 1,
              unfinished_count: 2,
              pending_count: 1,
              unfinished: [
                { kind: "conversation", source_id: "s1", reason: "缺少消息体", category: "unfinished" },
                { kind: "memory", source_id: "m1", reason: "对应书尚未迁入", category: "pending" },
              ],
              error_message: "",
              retryable: true,
            },
            records: [],
            has_legacy_data: true,
            retryable: true,
            source_retained: true,
          },
        });
      }
      return previous ? previous(url, ...args) : Promise.resolve({ code: 0, data: {} });
    });
    render(
      <LegacyMigrateModal
        open
        candidates={[cand({ suppressed: true, receipt_acked: true, carried: true })]}
        quarantined={quarantined}
        onClose={vi.fn()}
        onDone={vi.fn()}
      />,
    );
    expect(await screen.findByRole("button", { name: "立即迁移" })).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByTestId("assistant-migration-headline").textContent).toBe(
        "作品、模型配置、角色库已完成迁移；助手数据有 2 项未完成。已完成的内容可以使用；旧文件仍保留，重试不会重复导入。",
      ),
    );
    expect(screen.getByTestId("assistant-migration-region")).toBeTruthy();
    expect(screen.getByTestId("assistant-migration-boundary").textContent).toContain(
      "作品、模型配置、角色库可在旧版本继续使用",
    );
    // 仍是三块原始候选/操作，不是第四块：只有一个“立即迁移”，没有助手专用迁移按钮。
    expect(screen.getAllByRole("button", { name: "立即迁移" })).toHaveLength(1);
    expect(screen.getByTestId("assistant-migration-retry")).toBeTruthy();
    expect(screen.getByTestId("assistant-migration-unfinished-toggle").textContent).toContain(
      "查看未完成项",
    );
    fireEvent.click(screen.getByTestId("assistant-migration-retry"));
    await waitFor(() =>
      expect(
        postMock.mock.calls.filter(([url]) => String(url).includes("/start")),
      ).toHaveLength(1),
    );
  });
});

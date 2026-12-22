/** c-agent-client-sync 3.9：deleted 清理页固定文案与三个状态按钮。 */
import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import AccountCleanupPage from "@/components/AccountCleanupPage";
import type { UseAccountCleanupResult } from "@/hooks/useAccountCleanup";
import { EMPTY_ACCOUNT_CLEANUP_SNAPSHOT } from "@/lib/accountCleanup";

function cleanup(
  over: Partial<UseAccountCleanupResult> = {},
): UseAccountCleanupResult {
  return {
    ...EMPTY_ACCOUNT_CLEANUP_SNAPSHOT,
    active: true,
    retry: vi.fn(async () => {}),
    acknowledge: vi.fn(),
    refresh: vi.fn(async () => {}),
    ...over,
  };
}

function renderPage(cleanupValue: UseAccountCleanupResult) {
  return render(
    <MemoryRouter initialEntries={["/login"]}>
      <Routes>
        <Route path="/login" element={<AccountCleanupPage cleanup={cleanupValue} />} />
        <Route path="/novels" element={<div data-testid="shelf-probe" />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("账号 deleted 清理页（3.9）", () => {
  it("pending：固定“正在清理本机助手数据……”，不出现已清理", () => {
    renderPage(
      cleanup({ phase: "pending", cleanup_status: "pending", user_id: "u1", busy: true }),
    );
    expect(screen.getByTestId("account-cleanup-pending").textContent).toBe(
      "正在清理本机助手数据……",
    );
    expect(screen.queryByText(/已清理/)).toBeNull();
    expect(screen.queryByTestId("account-cleanup-retry")).toBeNull();
  });

  it("failed：固定失败文案 + 重试清理，不显示已清理；点击重试", () => {
    const c = cleanup({ phase: "failed", cleanup_status: "failed", user_id: "u1" });
    renderPage(c);
    expect(screen.getByTestId("account-cleanup-failed").textContent).toBe(
      "清理还没有完成，助手数据可能仍有残留。请重试清理。",
    );
    expect(screen.queryByText(/已清理/)).toBeNull();
    fireEvent.click(screen.getByTestId("account-cleanup-retry"));
    expect(c.retry).toHaveBeenCalledTimes(1);
  });

  it("done：只有 done 才显示完整成功文案；知道了/继续查看作品均 ack，后者回书架", () => {
    const c = cleanup({
      phase: "done",
      cleanup_status: "done",
      user_id: "u1",
      signal_version: 2,
    });
    renderPage(c);
    expect(screen.getByTestId("account-cleanup-done").textContent).toBe(
      "账号已删除。助手对话、记忆、决策与画像已清理；作品仍保留在本机。",
    );
    expect(screen.queryByRole("button", { name: "重试清理" })).toBeNull();
    fireEvent.click(screen.getByTestId("account-cleanup-acknowledge"));
    expect(c.acknowledge).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("account-cleanup-continue"));
    expect(c.acknowledge).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("shelf-probe")).toBeTruthy();
  });
});

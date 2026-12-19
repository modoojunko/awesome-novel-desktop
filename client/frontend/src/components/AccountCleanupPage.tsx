/**
 * c-agent-client-sync 3.9 / frontend-auth-heal：账号 deleted 清理页。
 * 全屏、只在 lib/accountCleanup 的显式 deleted 状态激活时由 ClientShell 显示。
 * 固定文案：pending / failed / done；成功前不出现“已清理”。
 */

import { useNavigate } from "react-router-dom";
import type { UseAccountCleanupResult } from "@/hooks/useAccountCleanup";
import "./AccountCleanupPage.css";

export default function AccountCleanupPage({
  cleanup,
}: {
  cleanup: UseAccountCleanupResult;
}) {
  const navigate = useNavigate();
  const done = cleanup.phase === "done";
  return (
    <div
      className="account-cleanup-page"
      data-testid="account-cleanup-page"
      data-phase={cleanup.phase}
      data-user-id={cleanup.user_id ?? ""}
    >
      <div className="account-cleanup-card">
        <h1 className="account-cleanup-title">账号已删除</h1>
        {cleanup.phase === "pending" && (
          <p
            className="account-cleanup-copy"
            data-testid="account-cleanup-pending"
            role="status"
            aria-live="polite"
          >
            正在清理本机助手数据……
          </p>
        )}
        {cleanup.phase === "failed" && (
          <>
            <p
              className="account-cleanup-copy"
              data-testid="account-cleanup-failed"
              role="alert"
            >
              清理还没有完成，助手数据可能仍有残留。请重试清理。
            </p>
            <div className="account-cleanup-actions">
              <button
                type="button"
                className="account-cleanup-btn primary"
                data-testid="account-cleanup-retry"
                disabled={cleanup.busy}
                onClick={() => {
                  void cleanup.retry();
                }}
              >
                重试清理
              </button>
            </div>
          </>
        )}
        {done && (
          <>
            <p
              className="account-cleanup-copy"
              data-testid="account-cleanup-done"
              role="status"
              aria-live="polite"
            >
              账号已删除。助手对话、记忆、决策与画像已清理；作品仍保留在本机。
            </p>
            <div className="account-cleanup-actions">
              <button
                type="button"
                className="account-cleanup-btn primary"
                data-testid="account-cleanup-acknowledge"
                onClick={() => {
                  cleanup.acknowledge();
                }}
              >
                知道了
              </button>
              <button
                type="button"
                className="account-cleanup-btn"
                data-testid="account-cleanup-continue"
                onClick={() => {
                  cleanup.acknowledge();
                  navigate("/novels", { replace: true });
                }}
              >
                继续查看作品
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

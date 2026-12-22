// c-agent-client-sync 4.2/4.4：覆盖提示的本地草稿动作（非阻塞、仅内存/挂载期）。
// 这里不提供“撤销助手这次更新”：那是对话回执 write.effect 卡上的独立入口。
import { useSyncExternalStore } from "react";
import {
  getLocalDraftSnapshotState,
  loadLocalDraftSnapshot,
  subscribeLocalDraftSnapshots,
} from "@/lib/localDraftSnapshots";

export default function DraftCoveragePrompt() {
  const state = useSyncExternalStore(
    subscribeLocalDraftSnapshots,
    getLocalDraftSnapshotState,
    getLocalDraftSnapshotState,
  );
  if (state.entries.length === 0 && !state.notice) return null;
  return (
    <div data-testid="draft-coverage-prompt" role="status" className="draft-coverage-prompt">
      {state.entries.map((entry) => (
        <div
          key={entry.id}
          data-testid={`draft-coverage-entry-${entry.id}`}
          className="draft-coverage-entry"
        >
          <div
            className="draft-coverage-message"
            data-testid={`draft-coverage-message-${entry.id}`}
          >
            {entry.prompt}
          </div>
          <div
            className="draft-coverage-helper"
            data-testid={`draft-coverage-helper-${entry.id}`}
          >
            {entry.helper}
          </div>
          <button
            type="button"
            className="text-btn draft-coverage-load"
            data-testid={`draft-load-${entry.id}`}
            onClick={() => loadLocalDraftSnapshot(entry.id)}
          >
            载入我的未保存草稿
          </button>
        </div>
      ))}
      {state.notice && (
        <div role="status" data-testid="draft-coverage-notice" className="draft-coverage-notice">
          {state.notice.text}
        </div>
      )}
    </div>
  );
}

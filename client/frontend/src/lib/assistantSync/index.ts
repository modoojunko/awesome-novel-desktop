/**
 * c-agent-client-sync 前端同步基础切片（1.1 静态契约 + 3.1 store/reducer）。
 *
 * 与旧 Aui2Dock / ChatAnywhere 接线并存：protocol/reducer/chatAdapter 是纯函数，
 * useAssistantSync 提供可选 React 入口；不创建模块级 store、不订阅网络事件、
 * 不修改旧 UI 行为。
 */
export * from "./protocol";
export * from "./reducer";

// 3.1 渲染适配层 + React 入口
export * from "./conversationAssembler";
export * from "./chatAdapter";
export * from "./useAssistantSync";

// 3.2 网络 transport / 订阅管理器 / React runtime 入口
export * from "./assistantSyncTransport";
export * from "./assistantSyncManager";
export * from "./assistantSyncQueue";
export * from "./useAssistantSyncRuntime";

import { useEffect } from "react";
import { useLocation } from "react-router-dom";
import { Toaster, toast } from "@/lib/toast";
import { useAuthHeal } from "@/hooks/useAuthHeal";
import { useAccountCleanup } from "@/hooks/useAccountCleanup";
import AccountCleanupPage from "@/components/AccountCleanupPage";
import Navbar from "@/components/Navbar";
import UpdateNotice from "@/components/UpdateNotice";
import ExpiryNoticeBar from "@/components/ExpiryNoticeBar";
import StatusBar from "@/components/StatusBar";
import { LicenseProvider } from "@/components/novel/license/LicenseProvider";

export default function ClientShell({ children }: { children: React.ReactNode }) {
  useAuthHeal(); // 启动自愈登录态：后端会话有效则写回 localStorage
  const { pathname } = useLocation();
  const cleanup = useAccountCleanup(); // 只认本地后端持久 deleted 信号
  // 书内态（/novel/*）：全局顶栏让位给工作台行头（Navbar 返回 null），两条提示条
  // 也随之下场——由 NovelWorkspace 渲染在其应用栏之下（c-update-strip-below-appbar），
  // 提示条永不把顶栏从窗口顶端推走。
  const immersive = pathname.startsWith("/novel/");

  useEffect(() => {
    const handler = (e: PromiseRejectionEvent) => {
      toast.error(e.reason?.message || String(e.reason));
    };
    window.addEventListener("unhandledrejection", handler);
    return () => window.removeEventListener("unhandledrejection", handler);
  }, []);

  // deleted 清理页是全屏闸门：未 done 前不渲染正常路由/壳层（成功前不得显示已清理）。
  if (cleanup.active) {
    return (
      <>
        <AccountCleanupPage cleanup={cleanup} />
        <Toaster />
      </>
    );
  }

  // 权益上下文上移至壳层（c-account-control-center）：控制中心面板在全部已登录
  // 路由（含 /config）都有徽章数据。恒挂载（c-session-flip-stability）：登录态
  // 翻转只切换上下文值（未登录由 LicenseProvider 注 null 透传，不发 verify），
  // 壳层组件（更新/到期提示条、状态条）不再随翻转整树重挂、启动请求不重复触发。
  return (
    <LicenseProvider>
      <div className="app-shell">
        <Navbar />
        {!immersive && <UpdateNotice />}
        {!immersive && <ExpiryNoticeBar />}
        {children}
        <StatusBar />
        <Toaster />
      </div>
    </LicenseProvider>
  );
}

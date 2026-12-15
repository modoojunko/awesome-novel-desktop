import { resetLicenseCache } from '@/lib/licenseCache';
import { resetPackProbeState } from '@/lib/packProbe';
import { clearDialogQueue } from '@/lib/dialogQueue';
import { resetRegisteredModelCatalog } from '@/lib/modelCatalogReset';

const TOKEN_KEY = 'auth_token';
const USERNAME_KEY = 'auth_username';

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string, username: string) {
  localStorage.setItem(TOKEN_KEY, token);
  localStorage.setItem(USERNAME_KEY, username);
}

export function getUsername(): string | null {
  return localStorage.getItem(USERNAME_KEY);
}

export function isLoggedIn(): boolean {
  return !!getToken();
}

/**
 * 本地凭据/缓存收尾（不是受控登出入口）：清凭据并回首页。权益缓存同批清——
 * 换账号登录不得沿用上一账号的 verify 快照（c-silent-data-guards）。
 *
 * c-agent-client-sync 3.9：主动登出/换号必须先 POST /api/auth/account/logout |
 * /switch 成功（后端已 fence/取消 run/队列 held/保留历史），再调用本函数；失败
 * 不得提前调用。普通 401 走 handleAuthExpiry，不走这里。
 */
export function logout() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USERNAME_KEY);
  sessionStorage.setItem('manual_logout', '1');
  resetLicenseCache();
  resetPackProbeState(); // 写作能力探测缓存随登出清（换号不沿用，评审 P2-3）
  clearDialogQueue(); // c-lossless-upgrade：壳层弹窗队列随登出清（防跨账号串台）
  resetRegisteredModelCatalog(); // c-model-list-auto-refresh：配置与模型清单随登出清（防跨账号串台）
  window.location.hash = '#/';
}

# backend/auth_local/service.py
"""浏览器 OAuth 登录 + 30 天滚动验证"""

import base64
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import threading
import time
import urllib.parse
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from http_client import build_async_client

logger = logging.getLogger("auth_local.service")


# 从 config.json 读取 S端 API 地址，避免环境变量传递问题
def _normalize_server_api(base: str) -> str:
    """线上统一走 域名+/api/ 路由：配置裸域名（无路径）时自动补 /api。

    线上域名的路由规则用 /api/ 分流到 S端 后端，调用侧地址必须带该前缀；
    允许显式带自定义子路径的配置（非空 path 一律不改动），只兜裸域名。
    注意：该形态仅在 env SERVER_API_BASE 未设置时可达
    （c-server-api-sync 起 env 为部署真值，启动对齐会覆盖 config 残值）。
    """
    base = base.rstrip("/")
    if base and not urllib.parse.urlsplit(base).path:
        base += "/api"
    return base


def _get_server_api() -> str:
    return _normalize_server_api(
        get_local_config().get("server_api", "")
        or os.environ.get("SERVER_API_BASE")
        or "https://your-cloudbase-app.com/api"
    )


def _get_public_server_api() -> str:
    """宿主可访问的 S端 API 地址（前端打开授权页用）；默认与 SERVER_API_BASE 一致"""
    return _normalize_server_api(
        get_local_config().get("public_server_api", "")
        or os.environ.get("PUBLIC_SERVER_API")
        or _get_server_api()
    )


def device_challenge(device_secret: str) -> str:
    """配对挑战 = 本机配对密钥的 SHA-256（64 位小写 hex，随授权页 URL 提交）。"""
    import hashlib

    return hashlib.sha256((device_secret or "").encode("utf-8")).hexdigest()


# 临期预刷新余量（用户拍板 2026-10-20）：写作能力取包凭据周期必须短于 30 天登录
# 有效期——静默自愈在余量内即换新，保证任何取包时刻令牌恒新鲜（7 天 ≪ 30 天）
TOKEN_REFRESH_MARGIN_SECONDS = 7 * 24 * 3600


def token_expired(token: str, *, now: float | None = None, margin: float = 0.0) -> bool:
    """本地令牌是否已过期（或距到期不足 margin 余量）：仅解 JWT payload 读 exp，
    不做签名校验（安全判定始终在 S 端）。

    c-pack-auth-selfheal：静默刷新曾无条件沿用本地令牌，死令牌由此长存（2026-10-20
    真机实锤——用户完成浏览器重授权后仍无法自愈）。三段式/缺 exp/不可解析一律视同
    过期（宁换勿沿用：pair/exchange 幂等且廉价）。
    margin>0＝临期预刷新（用户拍板 10-20：写作能力取包凭据周期必须短于 30 天登录
    有效期——余量内即换，保证取包时令牌恒新鲜）。
    """
    if not token or token.count(".") != 2:
        return True
    try:
        seg = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
        exp = payload.get("exp")
    except (ValueError, TypeError, IndexError):
        return True
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return True
    return exp <= (time.time() if now is None else now) + margin


def _build_auth_url(
    public_api: str, pc_hash: str, pc_name: str, device_profile: str, challenge: str = "",
) -> str:
    """授权页地址：由 S端 前端 /auth 唯一承载（后端内联页已删除）。

    从 API 基址剥掉 /api 得 web origin；配置为自定义子路径（无 /api 后缀）
    时保持原样——该形态仅在 env SERVER_API_BASE 未设置时可达（同上）。
    device_profile 为 URL-safe Base64（无 padding），query 可原样拼接。
    challenge=本机配对密钥哈希（密语本体绝不上 URL）。
    """
    web_origin = public_api.rstrip("/").removesuffix("/api")
    return (
        f"{web_origin}/auth"
        f"?pc_hash={pc_hash}"
        f"&pc_name={urllib.parse.quote(pc_name)}"
        f"&device_profile={device_profile}"
        f"&challenge={challenge}"
    )


def _get_server_api_fallback() -> str:
    """S端 兜底基址：自定义域名解析抖动时 call_server_api 自动切直连。

    取值链：config.json.server_api_fallback → env SERVER_API_FALLBACK /
    AI_NOVEL_SERVER_API_FALLBACK → 空（无兜底，行为同旧版单基址）。
    """
    return _normalize_server_api(
        get_local_config().get("server_api_fallback", "")
        or os.environ.get("SERVER_API_FALLBACK")
        or os.environ.get("AI_NOVEL_SERVER_API_FALLBACK")
        or ""
    )


CONFIG_DIR = str(Path(os.environ.get("DATA_ROOT", "data")).resolve())
CONFIG_FILE = str(Path(CONFIG_DIR) / "config.json")
SESSION_DAYS = 30
POLL_INTERVAL = 2
POLL_TIMEOUT = 120

# 档位兜底名单（仅"无快照"分支使用，见 check_permission 分支 4）：
# 含归一化档位 pro/max 与历史档位名——兜老 S端 与首次升级未刷新的窗口
# （c-s-entitlement-sync：主判定路径不存在档位白名单，快照优先）。
FALLBACK_MEMBER_TIERS = ("trial", "standard", "pro", "max",
                         "monthly", "quarterly", "yearly", "lifetime")
# standard 入名单（tier-plan-four-tiers B1）：标准档不可购前无用户暴露；
# B3 3.1 准入闸分支重构后本名单退役为「目录皆无时的已知档兜底」。

# 快照完整性：features 是 list 且 limits.max_projects 键存在（Q3 三段式的判定前提）
def _snapshot_complete(ent) -> bool:
    return (
        isinstance(ent, dict)
        and isinstance(ent.get("features"), list)
        and isinstance(ent.get("limits"), dict)
        and "max_projects" in ent["limits"]
    )


# 档位标准配置镜像（与 docs/contracts/entitlement-defaults.json 同源，tests 对拍；
# 只用于"快照存在但不完整且重同步不可得"的极端分支——按档位标准给权限，不是瞎放开）
_TIER_ALIAS = {"monthly": "pro", "quarterly": "pro", "yearly": "pro", "lifetime": "pro"}
# v2（tier-plan-four-tiers，2026-10-05 拍板）——与 docs/contracts/entitlement-defaults.json
# 逐键对拍（tests/test_entitlement_sync.py 3.6）。trial=pro 同权含朱雀（ai-detect 留 PRO）；
# style-suggest/style-quant 已随蒸馏退役（c-style-quant-retire-draft-style）。
STANDARD_FALLBACK = {
    "none":     {"features": [], "limits": {"max_projects": 1}},
    "free":     {"features": [], "limits": {"max_projects": 1}},
    "standard": {"features": ["ai-plan",
                            "chapter-review",
                            "settings-ai-fields",
                            "outline-advanced-fields",
                            "ai-model",
                            "assistant-execute"],
                 "limits": {"max_projects": 3}},
    "pro":      {"features": ["ai-plan",
                            "chapter-review",
                            "settings-ai-fields",
                            "outline-advanced-fields",
                            "ai-model",
                            "assistant-execute",
                            "ai-generate",
                            "prompt-panel",
                            "ai-detect",
                            "deconstruct",
                            "kb-official"],
                 "limits": {"max_projects": None}},
    "max":      {"features": ["ai-plan",
                            "chapter-review",
                            "settings-ai-fields",
                            "outline-advanced-fields",
                            "ai-model",
                            "assistant-execute",
                            "ai-generate",
                            "prompt-panel",
                            "ai-detect",
                            "deconstruct",
                            "kb-official",
                            "image-generate",
                            "human-taste",
                            "assistant-diverge",
                            "ai-plot",
                            "deconstruct-import"],
                 "limits": {"max_projects": None}},
    "trial":    {"features": ["ai-plan",
                            "chapter-review",
                            "settings-ai-fields",
                            "outline-advanced-fields",
                            "ai-model",
                            "assistant-execute",
                            "ai-generate",
                            "prompt-panel",
                            "ai-detect",
                            "deconstruct",
                            "kb-official"],
                 "limits": {"max_projects": None}},
}


def _catalog_row_for(tier: str) -> dict | None:
    """档位目录缓存行（check-auth 下发的 tier_catalog.tiers）→ {features, max_projects}。

    行缺/缓存无 → None（调用方走后续兜底）。features 恒 list、max_projects 可 None。
    """
    catalog = get_local_config().get("tier_catalog") or {}
    rows = catalog.get("tiers") if isinstance(catalog, dict) else None
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, dict) or row.get("key") != tier:
            continue
        features = row.get("features")
        limits = row.get("limits") or {}
        return {
            "features": features if isinstance(features, list) else [],
            "max_projects": limits.get("max_projects") if isinstance(limits, dict) else 1,
        }
    return None


def standard_fallback_for(tier: str) -> dict:
    return STANDARD_FALLBACK.get(_TIER_ALIAS.get(tier, tier), STANDARD_FALLBACK["none"])


# 重同步节流：快照不完整时 async 门禁边界触发，60s 内不重复打 S端。
# 哨兵必须为 -inf：节流时钟是 time.monotonic()（相对系统开机），0.0 会让
# 刚开机的机器（uptime < 60s，如 CI runner）首调即被误节流——main CI 实锤
# 的间歇性 test_incomplete_snapshot_resyncs_once 失败即此因
_LAST_ENT_RESYNC = {"t": float("-inf")}

# S端 门户（购买/续费/开通试用入口），可通过 config.json 覆盖
DEFAULT_PORTAL_URL = "https://novel-s-web-ai-novel-test-d1ghsr86ra814c12c.webapps.tcloudbase.com"


# ── 本地配置缓存 ────────────────────────────────────────────────────────
# config.json 是**账号级持久层**（登录态 / 套餐 / 权益快照 / 设备指纹 / S端地址）：
# 它不该在每个请求上反复读文件——正常路径读内存，写入直更缓存，外部改动靠
# `(路径, mtime_ns, size)` 签名失效后重读。刷新链路不变：check-auth 与权益
# 重同步（`ensure_entitlement_snapshot`）拿到新值后走 `save_local_config` 写回。
_config_cache: dict | None = None
_config_cache_sig: tuple | None = None


def _config_signature() -> tuple | None:
    """文件签名：(路径, mtime_ns, size)；文件不存在返回 None。"""
    try:
        st = os.stat(CONFIG_FILE)
    except OSError:
        return None
    return (CONFIG_FILE, st.st_mtime_ns, st.st_size)


def _reset_config_cache() -> None:
    """清缓存（仅测试用；切 CONFIG_FILE 时签名自会失效）。"""
    global _config_cache, _config_cache_sig
    _config_cache, _config_cache_sig = None, None


def get_local_config() -> dict:
    """读本地会话配置（内存缓存 + 文件签名失效）。

    - 命中：文件 (mtime, size) 未变 → 直接返回缓存副本（热路径无文件 I/O）
    - 失效：外部程序改过（备份还原 / 手改 / e2e 注入）→ 重读
    - 容错：半截 JSON（外部正在写）→ 返回**上一次好值**，不降级成「未登录」
    """
    global _config_cache, _config_cache_sig
    sig = _config_signature()
    if sig is None:
        # 文件不存在（首次启动/被删）：空配置
        _config_cache, _config_cache_sig = None, None
        return {}
    if _config_cache is not None and sig == _config_cache_sig:
        return dict(_config_cache)
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        # 半截内容：只有同一路径的上一次好值才可复用（换路径时不得串味）
        logger.warning("event=config.read_failed path=%s", CONFIG_FILE)
        if _config_cache is not None and (_config_cache_sig or (None,))[0] == CONFIG_FILE:
            return dict(_config_cache)
        return {}
    if not isinstance(data, dict):
        if _config_cache is not None and (_config_cache_sig or (None,))[0] == CONFIG_FILE:
            return dict(_config_cache)
        return {}
    _config_cache, _config_cache_sig = data, sig
    return dict(data)


# 写入串行锁（同进程并发调用时避免 tmp/replace 互踩；跨进程靠唯一 tmp 名＋重试）
_config_write_lock = threading.Lock()

# Windows 上 os.replace 撞共享冲突（WinError 32）的重试节奏：杀软扫描/他进程短暂持句柄
_CONFIG_REPLACE_ATTEMPTS = 6
_CONFIG_REPLACE_BACKOFF = 0.05  # 秒；第 n 次退避 n*50ms，总预算约 0.75s


def save_local_config(config: dict):
    """**原子写**（temp + `os.replace`，读方永不看到半截）+ 直更内存缓存。

    Windows 现场（2026-10-06，用户机 uvicorn.log）：`os.replace` 偶发
    `PermissionError: [WinError 32] 另一个程序正在使用此文件` —— 杀软实时扫描或他进程
    短暂持有 config.json 句柄，check-auth 因此 500 一次（前端能自愈重试，但用户可见）。
    对策：tmp 名带 pid＋随机串（并发写不互踩）＋短退避重试；仍失败才抛，且清掉自己的 tmp。"""
    global _config_cache, _config_cache_sig
    Path(CONFIG_DIR).mkdir(parents=True, exist_ok=True)
    tmp = f"{CONFIG_FILE}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    with _config_write_lock:
        Path(tmp).write_text(
            json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        try:
            for attempt in range(_CONFIG_REPLACE_ATTEMPTS):
                try:
                    os.replace(tmp, CONFIG_FILE)
                    break
                except PermissionError as e:
                    if attempt == _CONFIG_REPLACE_ATTEMPTS - 1:
                        raise
                    # 每次重试都留痕：现场据此区分"杀软瞬态扫描"与"他进程长期持锁"
                    logger.warning(
                        "config.json 被占用，重试 %d/%d：%s（tmp=%s）",
                        attempt + 1,
                        _CONFIG_REPLACE_ATTEMPTS,
                        e,
                        tmp,
                    )
                    time.sleep(_CONFIG_REPLACE_BACKOFF * (attempt + 1))
        finally:
            if os.path.exists(tmp):  # 成功时 replace 已搬走；失败路径不留半截 tmp
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        _config_cache = dict(config)
        _config_cache_sig = _config_signature()


def load_or_create_config() -> dict:
    cfg = get_local_config()
    changed = False
    defaults = {
        "pc_hash": "",
        "pc_name": "",
        # 本机配对密钥（s-security-hardening）：换取令牌的唯一凭据；哈希随授权页提交
        "device_secret": "",
        "api_key": "",
        "api_base_url": "https://api.deepseek.com/anthropic",
        "api_model": "deepseek-v4-flash",
        "token": "",
        "username": "",
        "tier": "none",
        "expires_at": "",
        "last_login_at": "",
        "server_api": "",
        "portal_url": DEFAULT_PORTAL_URL,
        "deletion_pending": False,
        "entitlement": None,
    }
    for k, v in defaults.items():
        if k not in cfg:
            cfg[k] = v
            changed = True
    if not cfg.get("pc_hash"):
        cfg["pc_hash"] = generate_pc_hash()
        cfg["pc_name"] = platform.node() or "My PC"
        changed = True
    if not cfg.get("device_secret"):
        import secrets as _secrets

        cfg["device_secret"] = _secrets.token_urlsafe(32)  # 32 字节 = 256 位熵
        changed = True
    # 环境变量中的 SERVER_API_BASE 为部署真值：显式设置且与 config 不一致时对齐并持久化
    # （c-server-api-sync——旧逻辑「仅空时写入一次」会让 env 变更被残值永久遮蔽：
    #   切换 S端 部署后登录凭证回传/校验全部打向已弃地址，用户卡死登录页）
    env_base = os.environ.get("SERVER_API_BASE")
    # raw 比较：env 形态变化（裸域名↔带 /api）触发一次对齐落盘后即幂等收敛，无功能影响
    if env_base and cfg.get("server_api") != env_base:
        cfg["server_api"] = env_base
        changed = True
    # portal_url 同款对齐（c-package-public-endpoints）：打包端从 release.json 烘入门户源，
    # 治旧包（v0.23–v0.25）写入 config 的 test 环境残值；缺省空串＝本地开发无烘焙不动
    env_portal = os.environ.get("PORTAL_URL")
    if env_portal and cfg.get("portal_url") != env_portal:
        cfg["portal_url"] = env_portal
        changed = True
    if changed:
        save_local_config(cfg)
    return cfg


# ── 平台身份标识（设备指纹 / pc_hash 单一事实源）───────────────────────────
# 同一台机器必须产出同一身份：只实现 Windows wmic 的旧采集在 macOS/Linux 上
# 会静默退化为 sha256(主机名)，主机名随网络漂移 → S端 把同机反复注册成新设备。
# 优先级链：macOS IOPlatformUUID → Windows SMBIOS UUID → Windows MachineGuid
# → Linux machine-id → platform.node()；每级命令缺失/失败/占位值一律静默降级。

_identity_memo: str | None = None


def _reset_identity_memo() -> None:
    """清身份缓存（仅测试用；monkeypatch 子进程前必须先清，防串味）。"""
    global _identity_memo
    _identity_memo = None


def _run_command(cmd: list[str]) -> str:
    """跑外部命令返回 stdout；命令缺失/超时/非零一律空串，由调用方降级。"""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _is_valid_identity(raw: str) -> bool:
    """占位值检测：空串、去连字符后全 0 / 全 F（老主板占位 UUID）视为无效。"""
    compact = raw.strip().strip('"').replace("-", "").lower()
    if not compact:
        return False
    return compact.strip("0") != "" and compact.strip("f") != ""


def _identity_darwin() -> str:
    match = re.search(
        r'"IOPlatformUUID"\s*=\s*"([^"]+)"',
        _run_command(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]),
    )
    return match.group(1) if match else ""


def _identity_windows() -> str:
    # wmic 自 Windows 11 24H2 起默认移除，统一走 PowerShell CIM；
    # SMBIOS UUID 缺失/占位时降级注册表 MachineGuid（普通用户可读）。
    ps_uuid = _run_command(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "(Get-CimInstance Win32_ComputerSystemProduct).UUID",
        ]
    )
    if _is_valid_identity(ps_uuid):
        return ps_uuid
    match = re.search(
        r"MachineGuid\s+REG_SZ\s+(\S+)",
        _run_command(
            [
                "reg",
                "query",
                r"HKLM\SOFTWARE\Microsoft\Cryptography",
                "/v",
                "MachineGuid",
            ]
        ),
    )
    return match.group(1) if match else ""


def _identity_linux() -> str:
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            val = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if _is_valid_identity(val):
            return val
    return ""


def _platform_identity() -> str:
    """当前机器的稳定身份标识（进程内 memoize；不落盘——硬件级标识本身稳定，
    config.json 缓存反而在磁盘镜像克隆时带出源机旧身份）。"""
    global _identity_memo
    if _identity_memo is not None:
        return _identity_memo
    for collector in (_identity_darwin, _identity_windows, _identity_linux):
        raw = collector()
        if _is_valid_identity(raw):
            _identity_memo = raw
            return raw
    _identity_memo = platform.node() or "unknown"
    return _identity_memo


def generate_pc_hash() -> str:
    return hashlib.sha256(_platform_identity().encode()).hexdigest()[:32]


def collect_device_profile() -> dict:
    """采集当前设备硬件信息，构造 DeviceProfile"""
    fingerprint = hashlib.sha256(_platform_identity().encode()).hexdigest()
    return {
        "fingerprint": fingerprint,
        "hostname": platform.node() or "",
        "os": platform.platform() or "",
        "os_arch": platform.machine() or "",
    }


def encode_device_profile(device_info: dict) -> str:
    """DeviceProfile → URL-safe Base64（无 padding）"""
    payload = {
        "f": device_info.get("fingerprint", ""),
        "h": device_info.get("hostname", ""),
        "o": device_info.get("os", ""),
        "a": device_info.get("os_arch", ""),
    }
    raw = json.dumps(payload, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


async def call_server_api(
    endpoint: str,
    method: str = "GET",
    params: dict | None = None,
    json_body: dict | None = None,
    with_token: bool = False,
) -> dict:
    """S端 调用（主/兜底基址自动切换）。

    `with_token=True`：附本地会话令牌（Authorization: Bearer）——供需登录的 S端
    端点（prompt-pack/key 换钥）使用；免鉴权端点（check-auth/pair-exchange）维持
    False（c-prompt-pack-client 联调实勘：本函数原本不带头，换钥端点必 401）。
    """
    # 主基址失败（自定义域名解析抖动/超时）自动切兜底基址，终端用户零感知
    bases = list(
        dict.fromkeys(
            b for b in (_get_server_api(), _get_server_api_fallback()) if b
        )
    )
    last_err_msg = "S端 不可达"
    for base in bases:
        url = f"{base}/{endpoint}"
        try:
            # 60s：云托管 MinNum=0 缩容后首次请求需冷启动（30-60s），10s 会误报超时
            headers = None
            if with_token:
                tok = load_or_create_config().get("token", "")
                headers = {"Authorization": f"Bearer {tok}"} if tok else None
            async with build_async_client(timeout=60) as client:
                if method == "GET":
                    resp = await client.get(url, params=params, headers=headers)
                else:
                    resp = await client.post(url, json=json_body, headers=headers)
                try:
                    out = resp.json()
                except ValueError:
                    out = None
                if resp.status_code == 401:
                    # HTTP 401 与「不可达」分离（c-pack-auth-selfheal D5）：换钥消费方
                    # 据此终态 auth，不再与网关冷启动/断网共用 code -1；
                    # envelope 内的 code（如 -1「无效的令牌」）以 HTTP status 为准
                    msg = out.get("msg") if isinstance(out, dict) else None
                    return {"code": 401, "msg": msg or "登录状态已失效"}
                if out is not None:
                    return out
                # 云托管网关冷启动/重启期间可能返回空体或 HTML 错误页
                return {"code": -1, "msg": f"S端响应异常（HTTP {resp.status_code}）"}
        except httpx.TimeoutException:
            last_err_msg = "网络超时"
            logger.warning("event=s_api_call_timeout base=%s endpoint=%s", base, endpoint)
        except httpx.RequestError as e:
            last_err_msg = f"网络错误: {e!s}"
            logger.warning("event=s_api_call_error base=%s endpoint=%s error=%s", base, endpoint, e)
    return {"code": -1, "msg": last_err_msg}


DELETED_SESSION_MESSAGE = "登录状态已失效（账号可能已注销）。你设备上的作品仍完好保留。"

_LOGIN_CREDENTIAL_KEYS = (
    "token",
    "username",
    "expires_at",
    "last_login_at",
    "entitlement_fetched_at",
)


def _clear_login_config_fields(cfg: dict) -> dict:
    """清登录凭据字段（保留设备、AI 配置、作品等非登录配置）。

    c-agent-runtime-sqlite 3.7：普通会话失效、配对失败与显式 deleted 都沿用
    这同一组清理字段；新增的持久 deleted 信号绝不改写其它本地数据。
    """
    for key in _LOGIN_CREDENTIAL_KEYS:
        cfg[key] = ""
    cfg["tier"] = "none"
    cfg["entitlement"] = None
    cfg["tier_catalog"] = None
    # 注销撤销期与显式 deleted 是两回事：只清登录态时一并去掉暂停标记（旧行为）。
    cfg["deletion_pending"] = False
    return cfg


def clear_deleted_account_login_credentials(user_id: str) -> bool:
    """显式 deleted 账号清理入口在信号落库后调用：仅清当前同账号的登录字段。

    返回是否实际清理。配置写失败不让删除清理失败（信号已持久化，重启可续清）。
    """
    if not user_id:
        return False
    try:
        cfg = get_local_config()
        if not cfg or str(cfg.get("username") or "") != user_id:
            return False
        _clear_login_config_fields(cfg)
        save_local_config(cfg)
        return True
    except Exception as exc:  # noqa: BLE001 — 凭据清理由信号/客户端兜底
        logger.warning(
            "event=session.credential_clear_failed user=%s error=%s",
            user_id,
            exc,
        )
        return False


async def _read_persisted_deleted_account_state(user_id: str) -> dict | None:
    """只读查询持久 deleted 信号（旧库缺新表时安全降级为 None）。"""
    if not user_id:
        return None
    try:
        from assistant import agent_account_service as account_service
        from db import async_session

        async with async_session() as session:
            state = await account_service.get_account_state_view(session, user_id)
    except Exception as exc:  # noqa: BLE001 — 旧库缺表/DB 不可用不得破坏登录检查
        logger.warning(
            "event=account_state.read_failed user=%s error=%s", user_id, exc
        )
        return None
    if state is None or not state.deleted:
        return None
    return state.to_dict()


async def _persist_deleted_account_signal(
    user_id: str,
    *,
    source: str = "session_check",
) -> dict | None:
    """S端明确 ``deleted`` 时在清本地凭据前持久化账号删除信号。"""
    if not user_id:
        return None
    try:
        from assistant import agent_account_service as account_service
        from db import async_session

        async with async_session() as session:
            view = await account_service.ensure_deleted_state(
                session, user_id=user_id, source=source
            )
            await session.commit()
            return view.to_dict()
    except Exception as exc:  # noqa: BLE001 — 旧库缺表/DB 不可用保持原登录失效行为
        logger.warning(
            "event=account_state.persist_failed user=%s error=%s", user_id, exc
        )
        return None


async def _read_deleted_state_needing_cleanup() -> dict | None:
    """本地凭据已清后，登录检查仍能发现 pending/failed 的显式 deleted 状态。

    只回放 ``needs_cleanup`` 的账号；已 done 的最小状态由账号状态查询接口
    重放，不阻塞后续重新登录。旧库缺新表时同样静默降级为 None。
    """
    try:
        from assistant import agent_account_service as account_service
        from db import async_session

        async with async_session() as session:
            rows = await account_service.list_deleted_account_states(session)
    except Exception as exc:  # noqa: BLE001
        logger.warning("event=account_state.list_failed error=%s", exc)
        return None
    for view in rows:
        if view.needs_cleanup:
            return view.to_dict()
    return None


def _deleted_auth_response(state: dict) -> dict:
    """登录/会话检查对持久 deleted 状态的结构化重放（与 S端 deleted 分支同形）。"""
    return {
        "code": 1,
        "data": {
            "session_invalid": True,
            "deleted": True,
            "user_id": state.get("user_id"),
            "cleanup_status": state.get("cleanup_status"),
            "cleanup_attempts": state.get("cleanup_attempts"),
            "last_error": state.get("last_error"),
            "signal_version": state.get("signal_version"),
            "deleted_at": state.get("deleted_at"),
            "cleanup_done": state.get("cleanup_done"),
            "needs_cleanup": state.get("needs_cleanup"),
            "account_state": state,
            "message": DELETED_SESSION_MESSAGE,
        },
    }


def _deleted_verify_response(state: dict) -> dict:
    return {
        "valid": False,
        "deleted": True,
        "user_id": state.get("user_id"),
        "cleanup_status": state.get("cleanup_status"),
        "cleanup_attempts": state.get("cleanup_attempts"),
        "last_error": state.get("last_error"),
        "signal_version": state.get("signal_version"),
        "deleted_at": state.get("deleted_at"),
        "cleanup_done": state.get("cleanup_done"),
        "needs_cleanup": state.get("needs_cleanup"),
        "account_state": state,
        "msg": "账号已删除，请完成本机助手数据清理；作品仍保留在本机。",
    }


async def browser_auth(silent: bool = False) -> dict:
    """打开系统浏览器让用户在 S端 登录，后台轮询授权结果

    silent=True 时只静默检测是否已授权，不打开浏览器、不轮询
    """
    cfg = load_or_create_config()
    pc_hash = cfg["pc_hash"]

    # 本地已无当前身份（S端 deleted 分支会清 token/username）：仍可重放
    # 尚未清理完的显式 deleted 状态；done 状态交给 /account/state 重放。
    if not cfg.get("token") and not cfg.get("username"):
        pending_deleted = await _read_deleted_state_needing_cleanup()
        if pending_deleted is not None:
            return _deleted_auth_response(pending_deleted)

    # 当前 config 仍有账号标识时，本地显式 deleted 状态优先于 S端 check-auth：
    # 不调用 S、不写回 token，直接重放清理态，避免旧账号被“重新登录”复活。
    current_user = str(cfg.get("username") or "")
    if current_user:
        persisted_deleted = await _read_persisted_deleted_account_state(current_user)
        if persisted_deleted is not None:
            _clear_login_config_fields(cfg)
            save_local_config(cfg)
            logger.info(
                "event=session.deleted_replay user=%s cleanup_status=%s",
                current_user,
                persisted_deleted.get("cleanup_status"),
            )
            return _deleted_auth_response(persisted_deleted)

    # 静默模式：只查一次，不打开浏览器
    if silent:
        result = await call_server_api("check-auth", params={"pc_hash": pc_hash})
        if result.get("code") in (-1, 401):
            # S端 不可达（云托管缩容冷启动 503 / 网络断）：区别于「未登录」，
            # 前端 useAuthHeal 据此识别为可重试而非直接放弃。401（WAF/网关形态，
            # call_server_api 自 HTTP status 透传）同为可重试态——check-auth 免鉴权，
            # 业务侧不该 401，按不可达口径静默降级而非落未知码兜底
            return {"code": -1, "msg": result.get("msg", "S端 不可达")}
        if result.get("code") == 0:
            data = result["data"]
            # s-security-hardening：S端 轮询不再携带令牌（硬切）——
            # 本地无令牌（首装/掉登录）时以本机配对密钥走 pair/exchange 换取；
            # c-pack-auth-selfheal：沿用收紧为「有效才沿用」——过期/不可解析的令牌
            # 落 pair/exchange 换新（死令牌长存死锁的根治点）。
            if not data.get("token"):
                if cfg.get("token") and not token_expired(cfg["token"], margin=TOKEN_REFRESH_MARGIN_SECONDS):
                    data["token"] = cfg["token"]  # 保留本地有效令牌，仅刷新套餐数据
                else:
                    x = await call_server_api(
                        "pair/exchange",
                        method="POST",
                        json_body={"pc_hash": pc_hash, "device_secret": cfg.get("device_secret", "")},
                    )
                    xcode = x.get("code")
                    if xcode == 0 and x.get("data", {}).get("token"):
                        data = {**data, **x["data"]}
                    elif xcode in (-1, 401):
                        # 不可达/网关拒（401 由 call_server_api 自 HTTP status 透传）：
                        # 可重试态，保留现态静默降级
                        return {"code": -1, "msg": x.get("msg", "S端 不可达")}
                    elif xcode == 1 and cfg.get("token"):
                        # 配对终局失败且本地令牌已死（走到这说明无有效令牌）：
                        # 按既有失效清理全集清凭据，携独立标志引导重登（D3/D8）——
                        # 清凭据后前端不再被静默自动登录弹回，可真实到达授权入口
                        stale_user = cfg.get("username", "")
                        for k in ("token", "username", "expires_at", "last_login_at",
                                  "entitlement_fetched_at"):
                            cfg[k] = ""
                        cfg["tier"] = "none"
                        cfg["entitlement"] = None
                        cfg["tier_catalog"] = None
                        cfg["deletion_pending"] = False
                        save_local_config(cfg)
                        logger.info("event=session.pairing_broken user=%s", stale_user)
                        return {"code": 1, "data": {
                            "pairing_broken": True,
                            "message": "登录状态已过期，请重新登录；本地作品不受影响",
                        }}
                    else:
                        # 配对失败（本地无令牌：老安装包/密钥轮换后）或限流等可重试态：
                        # 不清本地数据，引导重新授权
                        return {"code": 1, "data": {"message": "请在桌面端重新登录以完成设备授权"}}
            # 登录成功前先重放本地持久 deleted 信号：即便 S端 仍下发旧会话，
            # 已显式删除的账号也不得写回登录态并重新进入助手数据。
            authenticated_user = str(data.get("username") or cfg.get("username") or "")
            if authenticated_user:
                persisted_deleted = await _read_persisted_deleted_account_state(
                    authenticated_user
                )
                if persisted_deleted is not None:
                    _clear_login_config_fields(cfg)
                    save_local_config(cfg)
                    logger.info(
                        "event=session.deleted_replay user=%s cleanup_status=%s",
                        authenticated_user,
                        persisted_deleted.get("cleanup_status"),
                    )
                    return _deleted_auth_response(persisted_deleted)
            cfg["token"] = data["token"]
            cfg["username"] = data.get("username", "")
            cfg["tier"] = data.get("tier", "none")
            cfg["expires_at"] = data.get("expires_at", "")
            cfg["entitlement"] = data.get("entitlement")   # 权益快照（entitlement-sync）
            cfg["tier_catalog"] = data.get("tier_catalog")  # 档位目录投影（tier-catalog）
            cfg["entitlement_fetched_at"] = datetime.now(UTC).isoformat()
            cfg["last_login_at"] = datetime.now(UTC).isoformat()
            cfg["deletion_pending"] = False  # 重新登录/撤销恢复：清除暂停标记
            save_local_config(cfg)
            await _ensure_local_user(cfg["username"])
            # 写作能力包：登录成功后静默同步（c-prompt-pack-client）
            try:
                from prompt_pack.sync import maybe_after_auth

                maybe_after_auth()
            except Exception:  # noqa: S110 —— 写作能力包同步绝不阻塞登录
                pass
            # 官方知识基线：层缺失时静默补装（c-kb-baseline-update-ux；已装零外呼）
            try:
                from kb.baseline import maybe_sync

                maybe_sync()
            except Exception:  # noqa: S110 —— 基线补装绝不阻塞登录
                pass
            return {
                "code": 0,
                "data": {
                    "message": "已登录",
                    "tier": cfg["tier"],
                    "token": cfg["token"],
                    # username 必须回传：前端 useAuthHeal 每次 check-auth 都会
                    # setToken(token, username)——缺省会把 localStorage 用户名擦空，
                    # 设置弹窗账号行随之消失（c-version-account-visibility 回归）
                    "username": cfg["username"],
                },
            }
        if result.get("code") == 2:
            # 注销撤销期（account-deletion）：付费与套餐功能暂停；凭据保留（可撤销恢复），
            # 结构化信号交由前端提示，不触发登出。暂停落地为本地权限标记，
            # check_permission() 读取后 allowed=False（AI/会员能力冻结，撤销即恢复）。
            data = result.get("data", {})
            cfg["deletion_pending"] = True
            save_local_config(cfg)
            return {
                "code": 2,
                "data": {
                    "deletion_pending": True,
                    "days_left": data.get("days_left", 0),
                    "deadline": data.get("deadline", ""),
                    "message": "账号注销申请处理中，付费与套餐功能已暂停；可到网页控制台撤销。本地作品不受影响。",
                },
            }
        if result.get("code") == 3:
            # s-auth-outdated-signal：S端 标记该 pc_hash 客户端需更新——透传结构化
            # 载荷给前端（登录页 UpgradeGate 消费）。不清凭据、不改 config。
            data = result.get("data") or {}
            return {
                "code": 3,
                "data": {
                    "client_outdated": True,
                    "latest_version": data.get("latest_version", ""),
                    "download_url": data.get("download_url", ""),
                    "message": "需要更新后才能登录。你的作品都在这台电脑上。",
                },
            }
        if result.get("code") == 1:
            # S端 明确「未登录/会话失效」：曾登录过（config.json 有 token）说明会话已被
            # 服务端作废（典型=账号已注销/会话丢失）——清凭据并发结构化失效信号（design D6）。
            # 本地 SQLite 作品数据全程不触碰。
            if cfg.get("token"):
                stale_user = str(cfg.get("username") or "")
                server_deleted = bool(
                    (result.get("data") or {}).get("deleted")
                )
                # 普通 401/过期没有 deleted：绝不创建或改写 agent_account_states。
                # 只有 S端 明确 deleted（或本地已有显式 deleted 信号）才重放清理态。
                persisted = (
                    await _read_persisted_deleted_account_state(stale_user)
                    if stale_user
                    else None
                )
                if server_deleted and stale_user:
                    # 必须在清本地凭据之前落库；失败不阻塞原登录失效清理。
                    persisted = (
                        await _persist_deleted_account_signal(
                            stale_user, source="session_check"
                        )
                        or persisted
                    )
                deleted = bool(server_deleted or persisted is not None)
                _clear_login_config_fields(cfg)
                save_local_config(cfg)
                logger.info(
                    "event=session.invalidated user=%s deleted=%s",
                    stale_user,
                    deleted,
                )
                data: dict = {
                    "session_invalid": True,
                    "deleted": deleted,
                    "message": DELETED_SESSION_MESSAGE,
                }
                if persisted is not None:
                    data.update(
                        {
                            "user_id": persisted.get("user_id"),
                            "cleanup_status": persisted.get("cleanup_status"),
                            "cleanup_attempts": persisted.get("cleanup_attempts"),
                            "last_error": persisted.get("last_error"),
                            "signal_version": persisted.get("signal_version"),
                            "deleted_at": persisted.get("deleted_at"),
                            "cleanup_done": persisted.get("cleanup_done"),
                            "needs_cleanup": persisted.get("needs_cleanup"),
                            "account_state": persisted,
                        }
                    )
                return {"code": 1, "data": data}
            return {"code": 1, "data": {"message": "未登录"}}
        # 兜底：未知 code 按未登录处理（保持旧行为）

    # 采集设备信息并编码为 device_profile
    device_info = collect_device_profile()
    device_profile = encode_device_profile(device_info)

    # 构造授权页 URL（宿主可访问地址，由前端在宿主浏览器打开）
    pc_name = cfg.get("pc_name", "")
    auth_url = _build_auth_url(_get_public_server_api(), pc_hash, pc_name, device_profile,
                               challenge=device_challenge(cfg.get("device_secret", "")))
    return {"code": 1, "data": {"auth_url": auth_url, "message": "请在浏览器中完成登录"}}


async def verify_session() -> dict:
    """验证 30 天会话，返回套餐和剩余试用天数"""
    cfg = load_or_create_config()
    token = cfg.get("token", "")
    last_login = cfg.get("last_login_at", "")
    expires_at = cfg.get("expires_at", "")

    # 持久 deleted 状态优先于普通会话有效性的展示：账号已被显式删除时，
    # 会话检查只重放清理状态，不再把其当作普通登录用户。
    username = str(cfg.get("username") or "")
    if username:
        persisted_deleted = await _read_persisted_deleted_account_state(username)
        if persisted_deleted is not None:
            return _deleted_verify_response(persisted_deleted)

    if not token and not username:
        pending_deleted = await _read_deleted_state_needing_cleanup()
        if pending_deleted is not None:
            return _deleted_verify_response(pending_deleted)

    if not token:
        return {"valid": False, "msg": "未登录"}

    try:
        login_time = datetime.fromisoformat(last_login) if last_login else None
        if login_time and login_time.tzinfo is None:
            login_time = login_time.replace(tzinfo=UTC)
        if login_time and datetime.now(UTC) - login_time > timedelta(days=SESSION_DAYS):
            return {"valid": False, "msg": f"登录已超过 {SESSION_DAYS} 天，请重新登录"}
    except ValueError:
        return {"valid": False, "msg": "登录信息异常"}

    if login_time and datetime.now(UTC) < login_time:
        return {"valid": False, "msg": "系统时间异常"}

    # 套餐判定统一走 check_permission（tier/is_member/expired/project_limit/剩余天数）
    perm = check_permission()
    resp = {
        "valid": True,
        "tier": perm["tier"],
        "is_member": perm.get("is_member", False),
        "expired": perm.get("expired", False),
        "expires_at": expires_at,
        "project_limit": perm.get("project_limit"),
        "trial_remaining_days": perm.get("trial_remaining_days", 0),
        "entitlement_degraded": perm.get("entitlement_degraded", False),
        "tier_catalog": cfg.get("tier_catalog"),
    }
    if perm.get("entitlement") is not None:
        resp["entitlement"] = perm["entitlement"]  # 快照原文（无快照省略）
    if perm.get("entitlement_degraded"):
        # 降级详情三要素之一（tier-gating spec）：提示条可复制详情要带抓取时间
        resp["entitlement_fetched_at"] = cfg.get("entitlement_fetched_at", "")
    # 写作能力包状态（c-prompt-pack-client 3.4）：前端四态卡数据面
    try:
        from prompt_pack.sync import get_status

        resp["prompt_pack"] = get_status()
    except Exception:  # noqa: S110 —— 包状态是诊断增益，读取失败不拦 verify
        pass
    return resp


def _perm(tier: str, *, allowed: bool = True, is_member: bool = False,
          expired: bool = False, reason: str = "", msg: str = "",
          project_limit: int | None = 1, trial_remaining_days: int = 0,
          degraded: bool = False, entitlement: dict | None = None) -> dict:
    """check_permission 统一返回形状（新增 entitlement/entitlement_degraded 两个键）。"""
    d: dict = {
        "allowed": allowed,
        "tier": tier,
        "is_member": is_member,
        "expired": expired,
        "project_limit": project_limit,
        "trial_remaining_days": trial_remaining_days,
        "entitlement_degraded": degraded,
    }
    if entitlement is not None:
        d["entitlement"] = entitlement
    if reason:
        d["reason"] = reason
    if msg:
        d["msg"] = msg
    return d


def check_permission(now: date | None = None) -> dict:
    """检查当前用户套餐权限（c-s-entitlement-sync 快照驱动口径）

    判定优先级链（spec tier-access / entitlement-sync）：
    0) deletion_pending → 免费基线
    1) 免费档位 → 免费基线；trial 无到期生产收紧（与过期同口径），
       env ENTITLEMENT_LEGACY_TRIAL=1 保留旧宽限（仅 dev/test 注入）
    2) 本地过期/非法 → 免费基线（先于快照，快照可能更陈旧）
    3) 完整快照自证：is_member = features 非空或 max_projects 不限；
       project_limit = limits.max_projects（None=不限）
       快照存在但不完整 → 档位标准兜底 STANDARD_FALLBACK + degraded=True
       （重同步由 async 边界 ensure_entitlement_snapshot 负责，本函数零网络 IO）
    4) 无快照（老 S端 / 未刷新）→ FALLBACK_MEMBER_TIERS 档位兜底

    allowed 保留旧语义（False 仅出现在暂停/过期/信息异常），workflow.tier_bypass 据此旁路。
    """
    cfg = get_local_config()
    tier = cfg.get("tier", "none") or "none"
    expires_at = cfg.get("expires_at", "")
    now = now or datetime.now(UTC).date()
    ent = cfg.get("entitlement")

    def _remaining_days() -> int:
        if not expires_at:
            return 0
        try:
            return max(0, (date.fromisoformat(expires_at[:10]) - now).days)
        except ValueError:
            return 0

    # 0) 注销撤销期（account-deletion）：付费与套餐功能暂停；撤销后重新登录自动清除。
    if cfg.get("deletion_pending"):
        return _perm(tier, allowed=False, reason="deletion_pending",
                     msg="账号注销申请处理中，付费与套餐功能已暂停；可到网页控制台撤销。本地作品不受影响。",
                     trial_remaining_days=_remaining_days())

    # 1) 免费基线档 / trial 无到期收紧
    # 准入闸（tier-plan-four-tiers 3.1，design §3-A）：none/free → 免费基线；
    # **其余任何档名一律进快照/目录判定**（评审 §2-A：档位名单 SHALL NOT 出现在
    # 快照存在的主判定路径）。FALLBACK_MEMBER_TIERS 退役为分支 4 的已知档兜底。
    if tier in ("none", "free"):
        return _perm(tier, trial_remaining_days=_remaining_days())
    if (tier == "trial" and not expires_at
            and not os.environ.get("ENTITLEMENT_LEGACY_TRIAL")):
        return _perm(tier, allowed=False, expired=True, reason="trial_no_expiry",
                     msg="试用信息异常，已降为免费待遇 — 开通套餐或联系客服恢复",
                     trial_remaining_days=0)

    # 2) 到期检查（lifetime 永不过期；无到期数据对付费档保留旧兼容）
    if tier != "lifetime" and expires_at:
        try:
            if date.fromisoformat(expires_at[:10]) < now:
                return _perm(tier, allowed=False, expired=True, reason="expired",
                             msg="套餐已过期，已降为免费待遇 — 续费后恢复全部功能",
                             trial_remaining_days=0)
        except ValueError:
            return _perm(tier, allowed=False, expired=True, reason="invalid",
                         msg="套餐信息异常",
                         trial_remaining_days=0)

    # 3) 快照优先
    if _snapshot_complete(ent):
        features = ent["features"]
        max_projects = ent["limits"]["max_projects"]
        is_member = bool(features) or max_projects is None
        return _perm(tier, is_member=is_member, project_limit=max_projects,
                     trial_remaining_days=_remaining_days(), entitlement=ent)
    if ent is not None:
        # 快照存在但不完整：重同步（async 边界）仍不可得 → 按档位标准兜底 + 降级标志
        fb = standard_fallback_for(tier)
        is_member = bool(fb["features"]) or fb["limits"]["max_projects"] is None
        return _perm(tier, is_member=is_member,
                     project_limit=fb["limits"]["max_projects"],
                     trial_remaining_days=_remaining_days(), degraded=True)

    # 4) 无快照：档位目录缓存（tier-catalog 新 S端 下发）优先——按目录行合成
    # features/limits；目录皆无（老 S端）退 FALLBACK_MEMBER_TIERS 已知档兜底。
    catalog_row = _catalog_row_for(tier)
    if catalog_row is not None:
        features = catalog_row["features"]
        max_projects = catalog_row["max_projects"]
        is_member = bool(features) or max_projects is None
        ent_synth = {"features": features, "limits": {"max_projects": max_projects}}
        return _perm(tier, is_member=is_member, project_limit=max_projects,
                     trial_remaining_days=_remaining_days(),
                     entitlement=ent_synth)
    if tier in FALLBACK_MEMBER_TIERS:
        return _perm(tier, is_member=True, project_limit=None,
                     trial_remaining_days=_remaining_days())
    return _perm(tier, trial_remaining_days=_remaining_days())


async def ensure_entitlement_snapshot() -> None:
    """快照三段式第一段（Q3）：本地快照存在但不完整时，静默重同步一次。

    只允许在 async 边界调用（deps 门禁 / 端点）——check_permission 保持同步纯读。
    60s 节流：离线等重同步不可得场景不逐请求打 S端。
    """
    import time as _time

    ent = get_local_config().get("entitlement")
    if ent is None or _snapshot_complete(ent):
        return
    now = _time.monotonic()
    if now - _LAST_ENT_RESYNC["t"] < 60:
        return
    _LAST_ENT_RESYNC["t"] = now
    try:
        await browser_auth(silent=True)  # code 0 即覆盖快照；其余码维持现状
    except Exception:  # noqa: BLE001 重同步失败不阻断门禁，走兜底
        logger.warning("event=entitlement_resync_failed")


async def _ensure_local_user(username: str) -> None:
    """Ensure the OAuth-authenticated S端 user exists in C端's local DB."""
    if not username:
        return
    try:
        from db import async_session
        from models.user import User

        async with async_session() as session:
            from sqlalchemy import select

            existing = await session.execute(select(User).where(User.id == username))
            if not existing.scalar_one_or_none():
                session.add(
                    User(
                        id=username,
                        email=f"{username}@s.local",
                        password_hash="*",
                        display_name=username,
                    )
                )
                await session.commit()
    except Exception:  # noqa: S110
        pass

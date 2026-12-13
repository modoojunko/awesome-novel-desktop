# client/packaging/pywebview_app.py
"""Awesome Novel 桌面应用入口 — pywebview 壳"""

import contextlib
import json
import os
import random
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

# 模块级导入：NativeBridge 方法内引用 webview 常量，函数级导入会让 F821 误判未定义；
# import 本身不初始化 GUI（start() 才会），--smoke 路径同样安全
import webview


def get_base_dir() -> Path:
    # Nuitka standalone（c-nuitka-full）：sys.frozen 恒 False，官方标记是主模块
    # globals 里的 __compiled__；datas 与二进制同目录（无 _MEIPASS 等价物）
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS)
    if "__compiled__" in globals():
        return Path(sys.executable).parent
    # Dev 模式: pywebview_app.py 在 client/packaging/build/ → 项目根目录
    return Path(__file__).parent.parent.parent


APP_DIR_NAME = "AwesomeNovel"
LEGACY_APP_DIR_NAME = "AI Novel"

# 提示词包验签公钥的生产默认（c-prompt-pack-delivery）：这是**公钥**，就该随包分发——
# 发布构建经 release.json 的 pack_pubkeys（vars.CLIENT_PACK_PUBKEYS 可覆盖，用于轮换）
# 注入 CLIENT_PACK_PUBKEYS env；本地直接打包（无 release.json 烘焙）也据此有钥可验。
# 签名私钥只在发布方离线保管，永不入仓/入产物。
PROD_PACK_PUBKEYS = '{"pack-k1":"UaJFasM5PBIB3Tg1o03cjG6Opeq5CaKtPv2ooLyNPPM="}'

# 自动升级清单验签公钥（c-silent-upgrade tasks 2.1）：{kid: base64(32B Ed25519)} JSON 串。
# 发布构建经 release.json 的 update_pubkeys（vars.CLIENT_UPDATE_PUBKEYS 可覆盖，用于轮换）
# 注入 CLIENT_UPDATE_PUBKEYS env；本地直接打包（无 release.json 烘焙）也据此有钥可验。
PROD_UPDATE_PUBKEYS = '{"update-k1":"Ktq81Y4Qf9cPapmfbLw2h4SGGo1E72X3HaGUxOBU/EU="}'

# 运行时可调参数与「装载挂死自愈」（shell-render-resilience）
SHELL_CONFIG_NAME = "shell.json"          # <运行目录>/shell.json，可选的人工调参文件（见 get_runtime_dir）
RENDER_HANG_MARKER = "render-hang.flag"   # 存在＝上次装载挂死过 → 从此固定走安全模式
RELAUNCH_ENV_KEY = "AI_NOVEL_SHELL_RELAUNCHED"  # 父进程注入给孩子：本进程＝重启代（最多重启一轮）
SAFE_MODE_ARGS = "--disable-gpu"          # 安全模式追加的 WebView2 参数（VM/无 GPU 渲染挂死常见解）
DEFAULT_BACKEND_TIMEOUT = 180             # 后端就绪等待（秒）。2026-10-06 现场：首次冷启动
                                          # 被杀软首扫 + 慢盘拖到 >60s 被判死（第二次才进来）
DEFAULT_APP_LOAD_TIMEOUT = 60             # 应用页装载看门狗（秒）
RUNTIME_PROBE_NAME = ".awesome-novel-write-probe"  # 安装目录可写性探针（写完即删）


def _appdata_base() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("APPDATA", "."))


def _migrate_legacy_appdata(base: Path) -> Path:
    """旧名目录 AI Novel → AwesomeNovel（一次性换名；失败不阻断、绝不丢数据）。

    macOS 上这个目录就是书稿数据目录（get_install_dir 冻结态直接取它），所以
    改名必须无痛：同卷 os.rename 原子换名，并在旧路径留一个指向新目录的符号
    链接——「装回旧版本」的用户照旧能找到自己的书。改名失败（被占用/权限不足）
    就继续用旧目录：名字可以晚点再换，书不能看不见。"""
    new = base / APP_DIR_NAME
    old = base / LEGACY_APP_DIR_NAME
    if not old.exists() or new.exists():
        return new
    try:
        old.rename(new)
    except OSError:
        return old
    try:
        old.symlink_to(new, target_is_directory=True)
    except OSError:
        pass  # 只是回滚兼容的便利，建不出来不影响本次启动
    return new


def get_appdata() -> Path:
    r"""用户级目录 — 跨平台；macOS 上它同时是书稿数据目录。
    Windows: %APPDATA%\AwesomeNovel；macOS: ~/Library/Application Support/AwesomeNovel。
    旧名 AI Novel 目录（≤v0.27 品牌）在 macOS 首启自动换名并在旧路径留软链；
    Windows 侧旧目录只剩历史日志，不迁移（卸载器两个都清）。

    Windows 安装版上它自 shell-runtime-dir 起只是**运行时文件的兜底**：
    安装目录可写时运行目录＝安装目录（与 data\ 在一起），写不了才落这里。"""
    base = _appdata_base()
    if sys.platform == "darwin":
        return _migrate_legacy_appdata(base)
    return base / APP_DIR_NAME


def get_local_appdata_dir() -> Path:
    """Windows 用户本地目录（%LOCALAPPDATA%\\AwesomeNovel）——安装器可计算的固定点。

    c-update-fail-safe：安装目录指针（install_dir.txt）与安装前快照（rollback\\）
    都放这里——不用 roaming（%APPDATA%），因为 Inno 的 `{localappdata}` 恒可解析，
    且两侧必须同源。非 Windows/缺 env 时回落到 appdata（测试环境可 monkeypatch）。
    """
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / APP_DIR_NAME
    return get_appdata()


def _write_install_dir_pointer(runtime_dir: Path) -> None:
    """启动时原子写安装目录指针（安装器目录预填的第一优先，c-update-fail-safe §4.1）。

    写失败只留日志、不阻断启动。仅冻结态写——dev 态写指针会让安装器把仓库目录
    当成「上次安装位置」。
    """
    try:
        base = get_local_appdata_dir()
        base.mkdir(parents=True, exist_ok=True)
        path = base / "install_dir.txt"
        tmp = path.with_name("install_dir.txt.tmp")
        tmp.write_text(str(get_install_dir()), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        log_line(runtime_dir, f"auto-update: install dir pointer write failed ({exc})")


def _rollback_root() -> Path:
    """安装前快照根（Windows 更新链用）：%LOCALAPPDATA%\\AwesomeNovel\\rollback。"""
    return get_local_appdata_dir() / "rollback"


def get_install_dir() -> Path:
    """数据目录（DATA_ROOT）。Windows 便携式：exe 同目录；macOS：不写进 .app bundle，
    数据放 Application Support（与运行时目录一致）。"""
    if getattr(sys, 'frozen', False) or "__compiled__" in globals():
        if sys.platform == "darwin":
            return get_appdata()
        return Path(sys.executable).parent
    # Dev 模式: 项目根目录
    return Path(__file__).parent.parent.parent


def _install_dir_writable(install_dir: Path) -> bool:
    """安装目录可写探测：写一个探针文件再删（判据＝真的写得进去，不是权限位猜的）。"""
    try:
        install_dir.mkdir(parents=True, exist_ok=True)
        probe = install_dir / RUNTIME_PROBE_NAME
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def get_runtime_dir() -> Path:
    r"""壳层运行时文件（日志/端口/错误页/挂死标记/调参）的落点（shell-runtime-dir）。

    Windows 安装版：安装目录写得进去就用安装目录——用户找得到（和 data\ 在一起），
    也从「翻 %APPDATA%」这件事里解放出来；写不进去（典型：装到 C:\Program Files
    且标准用户运行）回落 %APPDATA%\AwesomeNovel——诊断文件必须永远写得出来，
    这是壳层启动链的底线（写不出日志＝下次排查从零开始）。

    macOS / dev：等同 get_appdata()（macOS 上该目录同时是数据目录；dev 不往仓库里写）。"""
    appdata = get_appdata()
    if sys.platform == "darwin" or not (
        getattr(sys, "frozen", False) or "__compiled__" in globals()
    ):
        return appdata
    install_dir = get_install_dir()
    if _install_dir_writable(install_dir):
        return install_dir
    return appdata


def _legacy_runtime_dir(runtime_dir: Path) -> Path | None:
    """运行目录落在安装目录时，返回 %APPDATA% 旧位置作兼容读取源；同目录/异常＝None。

    v0.28.1 的 shell.json 指引写的是 %APPDATA%（当时运行目录只在那儿）；升到本版后
    用户按旧指引放的文件不该被静默忽略——只读兼容，不写回。"""
    try:
        appdata = get_appdata()
    except Exception:
        return None
    return None if appdata == runtime_dir else appdata


def get_resource_root() -> Path:
    """打包内前端 dist 与 reference 模板所在目录。
    onedir(Windows): _MEIPASS=_internal；.app(macOS): Contents/Frameworks(_MEIPASS)
    或 Contents/Resources(PyInstaller 把 datas 放这里，按实际布局探测)。"""
    base = get_base_dir()
    candidates = [base, base.parent / "Resources"]
    for cand in candidates:
        if (cand / "frontend").exists() and (cand / "reference").exists():
            return cand
    return base


def _load_release_json(res_root: Path) -> dict:
    """壳内直读资源根下的 release.json（缺/坏/非对象返回 {}；空值过滤＋strip，
    与 config.load_release_overrides 语义等价）。

    **永不 import config**（c-shell-release-env-order 实锤判例）：config 的
    DATABASE_URL / SERVER_API_BASE 是 import 期求值的模块常量，而 release 的
    env 注入段在本函数之后才跑——「先 import config 再注 env」＝CLIENT_VERSION
    注入被旁路，正式包库文件恒落 dev 哨兵名 novel-dev.db（v0.25–v0.30 真机全中；
    dev 环境 CLIENT_VERSION 本就空、CI 断言只验烘焙内容，双双测不出）。
    test_config_release.py 钉「壳禁 import config」＋「DATABASE_URL 随 CLIENT_VERSION」双门禁。
    """
    try:
        with open(res_root / "release.json", "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: str(v).strip() for k, v in raw.items() if str(v or "").strip()}


def _load_brand():
    """品牌桥接入（brand-name-single-source）：单源是 backend/brand.py。
    壳与后端的 sys.path 布局不同，这里自行引导；import 或取值任何异常都
    回落字面量默认——窗口创建路径上零新增可炸点（v0.15 教训）。"""
    try:
        backend_dir = get_base_dir() / "backend"
        if not backend_dir.exists():
            # Dev: 本文件在 client/packaging/build/ → backend 在 client/backend/
            backend_dir = Path(__file__).resolve().parents[2] / "backend"
        if str(backend_dir) not in sys.path:
            sys.path.insert(0, str(backend_dir))
        import brand

        return brand
    except Exception:
        class _BrandFallback:
            BRAND_NAME = "爱小说"
            BRAND_NAME_EN = "Awesome Novel"
            BRAND_MARK = "爱"
            BRAND_TAGLINE = "AI 辅助长篇小说写作"

        return _BrandFallback


def window_title() -> str:
    """系统窗口标题 = 品牌名（与产品名一致，替代历史「AI Novel」）。"""
    try:
        return _load_brand().BRAND_NAME
    except Exception:
        return "爱小说"


# ── 启动日志与失败兜底（shell-startup-diagnostics）─────────────────────────
# 现场形态：GUI 包「长期停在启动页」的报告，旧壳有两条静默失败路径——
# ① server 线程死在早段（try 之外）② 轮询线程异常。两者都零日志零提示，
# 只能靠猜。现在每一步都落 startup.log，且写日志永远不依赖 UI 线程
# （窗口挂死时仍要能写盘、能开浏览器兜底）。


def log_line(appdata: Path, message: str) -> None:
    """把一行带时间戳的启动日志追加到 <运行目录>/logs/startup.log（backend-logging
    单目录：全部诊断日志收进 logs/，求诊只看一个目录）。

    回退链（仅插头不改尾）：logs/ → 运行目录根 → 系统临时目录（极端：安装目录
    与 %APPDATA% 都写不进去）。再失败则静默——日志本身绝不能把启动打崩。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    for target in (appdata / "logs", appdata, Path(tempfile.gettempdir()) / APP_DIR_NAME):
        try:
            target.mkdir(parents=True, exist_ok=True)
            with open(target / "startup.log", "a", encoding="utf-8") as f:
                f.write(f"[{stamp}] {message}\n")
            return
        except Exception:
            continue


# ── 可调参数（shell.json）与「装载挂死自愈」（shell-render-resilience）──────
# 现场（2026-10-06 测试机 startup.log）：窗口活着、后端就绪、导航已发出，但 60 秒内
# WebView2 连 NavigationCompleted 都没发生（pywebview 的 loaded 事件不判导航成败——
# 连接被拒也会置位；超时＝整条 WebView2 链没走完）。根因待现场确认，本段给三条腿：
# ①参数可调（不改包就能试 flag／放宽超时）②挂死后自动进安全模式并自愈重启
# ③判据写进日志（WebView2 版本、pywebview 调试链、后端访问日志）。


def _clamp_timeout(value, default: int) -> int:
    """超时参数收敛到 5..600 秒；非法值回落默认——配置文件永远不能把启动打崩。"""
    try:
        return min(600, max(5, int(value)))
    except (TypeError, ValueError):
        return default


def load_shell_config(runtime_dir: Path, legacy_dir: Path | None = None) -> dict:
    r"""读 <运行目录>/shell.json（可选；不存在＝全默认）。

    legacy_dir：安装目录当运行目录时，顺带认一眼 %APPDATA%\AwesomeNovel\shell.json
    （v0.28.1 时代的位置）——升级到新版后调参不因位置变化被静默忽略；命中即留日志。

    支持键（都可缺省，非法值回落默认并留日志）：
      webview_args      str   追加给 WebView2 的浏览器参数
      backend_timeout   int   后端就绪等待秒数（5..600，默认 60）
      app_load_timeout  int   应用页装载看门狗秒数（5..600，默认 60）
      safe_mode         bool  强制开/关安全模式（缺省＝按 render-hang.flag 自动判定）
    """
    cfg: dict = {}
    path = runtime_dir / SHELL_CONFIG_NAME
    source = ""
    if not path.exists() and legacy_dir is not None and (legacy_dir / SHELL_CONFIG_NAME).exists():
        path = legacy_dir / SHELL_CONFIG_NAME
        source = "（旧位置 %APPDATA%）"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return cfg
    except Exception:
        log_line(runtime_dir, f"shell.json 读取失败{source}，按默认参数继续：\n" + traceback.format_exc())
        return cfg
    if source:
        log_line(runtime_dir, f"shell.json 取自 {path}{source}——建议挪到运行目录")
    if not isinstance(raw, dict):
        log_line(runtime_dir, f"shell.json 不是对象（{type(raw).__name__}），忽略")
        return cfg
    if "webview_args" in raw:
        if isinstance(raw["webview_args"], str) and raw["webview_args"].strip():
            cfg["webview_args"] = raw["webview_args"].strip()
        else:
            log_line(runtime_dir,
                     f"shell.json: webview_args={raw['webview_args']!r} 非法（需非空字符串），忽略")
    for key, default in (
        ("backend_timeout", DEFAULT_BACKEND_TIMEOUT),
        ("app_load_timeout", DEFAULT_APP_LOAD_TIMEOUT),
    ):
        if key in raw:
            cfg[key] = _clamp_timeout(raw[key], default)
            if cfg[key] != raw[key]:
                # 非数值回落默认 / 越界夹取都必须留痕：现场调参最怕"写了却没生效"
                log_line(runtime_dir,
                         f"shell.json: {key}={raw[key]!r} 不可用或越界（5..600），按 {cfg[key]} 秒生效")
    if "safe_mode" in raw:
        if isinstance(raw["safe_mode"], bool):
            cfg["safe_mode"] = raw["safe_mode"]
        else:
            log_line(runtime_dir,
                     f"shell.json: safe_mode={raw['safe_mode']!r} 非布尔，忽略（按标记自动判定）")
    return cfg


def render_hang_flagged(appdata: Path) -> bool:
    """上次运行把「应用页装载挂死」写进了 render-hang.flag。

    一旦置位就固定走安全模式（同一台机器/同一个 WebView2 运行时上，默认渲染路径
    已被证明会挂）——比每天赌一次强。回正常模式的出口：删掉该文件，或 shell.json
    写 "safe_mode": false。"""
    try:
        return (appdata / RENDER_HANG_MARKER).exists()
    except Exception:
        return False


def flag_render_hang(appdata: Path, note: str) -> None:
    """落「装载挂死」标记（写失败只留日志——兜底路径本身不能成为新炸点）。"""
    try:
        (appdata / RENDER_HANG_MARKER).write_text(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} {note}\n", encoding="utf-8"
        )
    except Exception:
        log_line(appdata, "写 render-hang.flag 失败：\n" + traceback.format_exc())


def safe_mode_enabled(appdata: Path, cfg: dict) -> bool:
    """安全模式判定：shell.json 显式值 > render-hang.flag 标记。"""
    if "safe_mode" in cfg:
        return bool(cfg["safe_mode"])
    return render_hang_flagged(appdata)


def webview_browser_args(cfg: dict, safe_mode: bool) -> str:
    """拼 WebView2 浏览器参数：配置里的 webview_args ＋（安全模式）--disable-gpu。"""
    parts = []
    if cfg.get("webview_args"):
        parts.append(cfg["webview_args"])
    if safe_mode:
        parts.append(SAFE_MODE_ARGS)
    return " ".join(parts)


# 叠加前的 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS 原值（首次 apply_webview_args 时记下；
# 自愈重启据此把孩子进程的环境还原成"用户原始态"）
_webview_args_original = None


def apply_webview_args(args: str) -> None:
    """把参数并进 WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS（必须在 create_window 之前调）。

    WebView2 对该环境变量是**追加**语义（官方文档：环境变量值 append 到
    CreateCoreWebView2EnvironmentWithOptions 的参数上），所以既不覆盖用户已有值，
    也不与 pywebview 自塞的 --disable-features=ElasticOverscroll 冲突。"""
    global _webview_args_original
    if _webview_args_original is None:
        # 记下叠加前的原值：自愈重启要把它原样交给孩子进程，否则孩子会二次叠加
        _webview_args_original = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
    if not args:
        return
    existing = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "").strip()
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"{existing} {args}".strip()


def webview2_version():
    """WebView2 Runtime 版本（读注册表；非 Windows/读不到返回 None，永不抛）。"""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except Exception:
        return None
    for hive, sub in (
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"
         r"\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_CURRENT_USER,
         r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    ):
        try:
            with winreg.OpenKey(hive, sub) as key:
                return winreg.QueryValueEx(key, "pv")[0]
        except Exception:
            continue
    return None


def attach_pywebview_log(appdata: Path) -> None:
    """把 pywebview 自己的调试日志旁路到 <运行目录>/logs/pywebview.log（单目录口径）。

    GUI 模式下 stderr 是 devnull——缺这一步，pywebview 的 Loading URL /
    loaded event fired 这些关键判据就是黑洞。"""
    try:
        import logging
        from logging.handlers import RotatingFileHandler

        logger = logging.getLogger("pywebview")
        if any(getattr(h, "_ai_novel_file", False) for h in logger.handlers):
            return
        logs_dir = appdata / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            logs_dir / "pywebview.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8"
        )
        handler._ai_novel_file = True
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
    except Exception:
        log_line(appdata, "挂 pywebview 文件日志失败：\n" + traceback.format_exc())


def relaunch_depth_exceeded() -> bool:
    """本进程是被自愈重启拉起来的一代（父进程注入的环境变量）。"""
    return os.environ.get(RELAUNCH_ENV_KEY) == "1"


def should_auto_relaunch(
    *,
    safe_mode: bool,
    frozen: bool,
    platform: str,
    already_relaunched: bool,
    safe_mode_opted_out: bool,
) -> bool:
    """装载挂死后的自愈重启判定（任何情况下最多一轮）。

    守卫 MUST NOT 依赖「下一代会进安全模式」这个前提——标记可能没写成功
    （磁盘/权限/杀软），用户也可能显式关了安全模式；只认重启深度（本进程已是
    重启代就不再重启）＋用户显式 opt-out。非 Windows／dev 模式照旧不重启。"""
    return (
        platform == "win32"
        and frozen
        and not safe_mode
        and not already_relaunched
        and not safe_mode_opted_out
    )


def relaunch_in_safe_mode(appdata: Path) -> bool:
    """拉起新实例（下一轮启动即安全模式）；失败返回 False 走常规兜底。"""
    try:
        import subprocess

        # 孩子进程拿**叠加前**的环境：新实例自己会按 shell.json＋标记重算参数，
        # 直接继承父进程的叠加值会重复（也避免把用户原值盖成父进程的合成值）。
        # 另注入重启深度标记：孩子即使再挂也只走兜底，不会无限重启。
        env = dict(os.environ)
        env[RELAUNCH_ENV_KEY] = "1"
        if _webview_args_original is None:
            env.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
        else:
            env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = _webview_args_original
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) if sys.platform == "win32" else 0
        subprocess.Popen([sys.executable], close_fds=True, creationflags=flags, env=env)
        log_line(appdata, f"auto relaunch: 已拉起新实例（{sys.executable}），本轮让位进安全模式")
        return True
    except Exception:
        log_line(appdata, "auto relaunch 失败：\n" + traceback.format_exc())
        return False


def _exit_soon(delay: float = 1.5) -> None:
    """窗口已挂死，走不了正常退出路径——延时强制退出（log_line 逐行落盘，已 flush）。"""
    threading.Timer(delay, lambda: os._exit(0)).start()


# 后端线程存活信号：start_server 一退出（含启动期异常）即置位——
# 健康轮询据此提前判负，不再干等满 60 秒。
_server_exited = threading.Event()

# 后端 Server 句柄（shell-hang-hardening 2.1）：关窗后据此有界请它退出
_server_handle = None

# hang dump 的文件句柄（faulthandler 写入目标；装配后由 cancel 关闭）
_HANG_DUMP_FILE = None


def _app_load_timeout() -> int:
    """应用页装载看门狗时长（秒），env 可调；非法值回落 60。

    优先级：shell.json（见 load_shell_config）> 本 env > 默认。"""
    try:
        return max(5, int(os.environ.get("AI_NOVEL_APP_LOAD_TIMEOUT", str(DEFAULT_APP_LOAD_TIMEOUT))))
    except Exception:
        return DEFAULT_APP_LOAD_TIMEOUT


def _backend_timeout() -> int:
    """后端就绪等待时长（秒），env 可调；非法值回落 60。优先级同 _app_load_timeout。"""
    try:
        return max(5, int(os.environ.get("AI_NOVEL_BACKEND_TIMEOUT", str(DEFAULT_BACKEND_TIMEOUT))))
    except Exception:
        return DEFAULT_BACKEND_TIMEOUT


def stop_server_gracefully(timeout: float = 3.0) -> bool:
    """窗口关闭后的**有界**后端收尾：请 uvicorn 退出并等线程回收（shell-hang-hardening 2.1）。

    返回是否在超时内回收。False 时调用方仍应强制退出——用户关窗的意图优先于在途请求
    （SQLite 是 WAL、日志逐行 flush，硬退不会坏库，代价面只有在途请求）。"""
    server = _server_handle
    if server is None:
        return True
    try:
        server.should_exit = True
    except Exception:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _server_exited.is_set():
            return True
        time.sleep(0.05)
    return _server_exited.is_set()


def _force_exit(code: int = 0) -> None:
    """进程强制下线。抽成函数是为了可测（单测替换它，避免把 pytest 一起带走）。"""
    os._exit(code)


def arm_hang_dump(appdata: Path, period: float = 60.0) -> None:
    """C 层看门狗（shell-hang-hardening 3.3）：周期把**全部线程栈**dump 到 hang-dump.txt。

    2026-10-06 现场：run 2 在装载注入段整体停摆——之后的 60 秒看门狗行与关窗行全都没写出来，
    即 Python 层已经跑不动了。GIL 被原生调用占死时，普通心跳/看门狗一起失效，只有
    faulthandler 的 C 层定时器还能落盘。装载成功后由 cancel_hang_dump 撤销，避免长会话
    无谓写盘（正常启动几秒内就会取消，实际几乎不产生 dump）。"""
    global _HANG_DUMP_FILE
    try:
        import faulthandler

        f = open(appdata / "hang-dump.txt", "w", encoding="utf-8")
        _HANG_DUMP_FILE = f
        faulthandler.enable(file=f, all_threads=True)
        faulthandler.dump_traceback_later(period, repeat=True, file=f, exit=False)
    except Exception:
        log_line(appdata, "faulthandler 装配失败：\n" + traceback.format_exc())


def cancel_hang_dump() -> None:
    """撤销 hang dump（装载成功/进程下线前）：先停 C 层定时器再关文件（flush）。"""
    global _HANG_DUMP_FILE
    try:
        import faulthandler

        faulthandler.cancel_dump_traceback_later()
        faulthandler.disable()  # 关文件后别让 handler 指向已关闭的 fd（否则 fatal 时 dump 会抛错丢失）
    except Exception:
        pass
    if _HANG_DUMP_FILE is not None:
        try:
            _HANG_DUMP_FILE.close()
        except Exception:
            pass
        _HANG_DUMP_FILE = None


# ── WebView2 子树随应用退出（Windows Job Object，shell-hang-hardening 2.4）─────
# 用户口径：关闭应用＝任务管理器里不再有 AwesomeNovel.exe，也不再有**由它拉起的**
# msedgewebview2.exe。软清理（pywebview 关窗时 dispose＋等 3s）覆盖不了"卡死/强杀"：
# 那些场景下没有任何 Python 代码会跑。Job Object 的 KILL_ON_JOB_CLOSE 是 OS 级语义——
# 句柄一关（＝我们进程以任何方式消失）job 内剩余进程全部被杀。
# 刻意只装 WebView2 子树、**不装我们自己**：① 自愈重启的孩子是普通子进程，不能被误杀；
# ② 不需要 CREATE_BREAKAWAY_FROM_JOB（嵌套 job 环境里 breakaway 是否成功不可控）。
_WEBVIEW_JOB = None
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000


def _win_child_pids(parent_pid: int, exe_name: str) -> list[int]:
    """枚举 parent_pid 的直接子进程里 exe 名匹配者（Toolhelp32；仅 Windows 调用）。

    句柄 API 必须显式声明 restype/argtypes：CreateToolhelp32Snapshot 返回的是 HANDLE
    （指针宽度），ctypes 默认按 c_int 取返回值——截断后 ① 失败时的 -1 与
    `c_void_p(-1).value` 恒不相等（失败判据变死代码，实测）② 句柄回传给
    Process32FirstW/CloseHandle 时也可能出错。"""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    TH32CS_SNAPPROCESS = 0x00000002
    k32 = ctypes.windll.kernel32
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:  # 0＝NULL，-1＝INVALID_HANDLE_VALUE
        raise OSError("CreateToolhelp32Snapshot 失败")
    pids: list[int] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.th32ParentProcessID == parent_pid and entry.szExeFile.lower() == exe_name:
                pids.append(int(entry.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return pids


def _create_kill_on_close_job():
    """建 KILL_ON_JOB_CLOSE 的 job（仅 Windows 调用）；失败抛异常由调用方降级。"""
    import ctypes
    from ctypes import wintypes

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.windll.kernel32
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise OSError("CreateJobObjectW 失败")
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(
        job, 9, ctypes.byref(info), ctypes.sizeof(info)  # 9 = JobObjectExtendedLimitInformation
    ):
        k32.CloseHandle(job)
        raise OSError("SetInformationJobObject 失败")
    return job


def contain_webview_children(appdata: Path, note: str = "") -> int:
    """把本进程拉起的 msedgewebview2.exe 纳入 KILL_ON_JOB_CLOSE 的 job（仅 Windows 生效）。

    返回本次新纳入的进程数。非 Windows 静默返回 0；枚举为空/任一 API 失败 → 留一行日志
    后照常继续（正常关窗仍有 pywebview 的 dispose 软清理兜底，本机制是"任何死法都干净"的
    硬保证，不是唯一防线）。调用点两拍：建窗后、应用页装载后各扫一次（WebView2 浏览器进程
    是异步起的，一次可能扫不到）。"""
    global _WEBVIEW_JOB
    if sys.platform != "win32":
        return 0
    try:
        import ctypes

        if _WEBVIEW_JOB is None:
            _WEBVIEW_JOB = _create_kill_on_close_job()
            log_line(appdata, f"webview containment{note}: job 已建（KILL_ON_JOB_CLOSE）")
        pids = _win_child_pids(os.getpid(), "msedgewebview2.exe")
        opened = 0
        added = 0
        if pids:  # 没有子进程就不去碰 windll（也让本函数在非 Windows 上可被桩测试覆盖）
            from ctypes import wintypes

            PROCESS_SET_QUOTA = 0x0100
            PROCESS_TERMINATE = 0x0001
            k32 = ctypes.windll.kernel32
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            for pid in pids:
                handle = k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
                if not handle:
                    continue
                opened += 1
                try:
                    if k32.AssignProcessToJobObject(_WEBVIEW_JOB, handle):
                        added += 1
                finally:
                    k32.CloseHandle(handle)
        # 分段留痕（评审整改）：真机验收要能分清"枚举不到"与"纳入失败"——否则机制静默失效
        # 与"这台机器没有 WebView2 子进程"在日志里长得一模一样。
        log_line(appdata,
                 f"webview containment{note}: 子进程 {len(pids)} 个，打开 {opened} 个，纳入 {added} 个")
        if pids and added == 0:
            log_line(appdata,
                     f"webview containment{note}: 枚举到 {len(pids)} 个却一个都没纳入"
                     "（句柄权限不足 / 已在他 job 且不允许嵌套？）——机制未生效，请连同上一行上报")
        return added
    except Exception:
        log_line(appdata, f"webview containment{note} 失败（降级继续）：\n" + traceback.format_exc())
        return 0


def start_server():
    """启动 FastAPI 后端（GUI 模式下跑在后台线程；退出即置 _server_exited）。"""
    appdata = get_runtime_dir()
    try:
        base_dir = get_base_dir()
        backend_dir = base_dir / "backend"
        if backend_dir.exists():
            sys.path.insert(0, str(backend_dir))

        # 安装目录: 数据就跟着 exe 走
        install_dir = get_install_dir()
        install_dir.mkdir(parents=True, exist_ok=True)
        # 运行时目录（日志/端口等）— 安装目录可写即安装目录，否则 appdata（get_runtime_dir）
        appdata.mkdir(parents=True, exist_ok=True)
        # 数据目录（DATA_ROOT）— 全新机器上 data/ 不存在，不建的话 sqlite 打不开 DB
        data_root = install_dir / "data"
        data_root.mkdir(parents=True, exist_ok=True)
        log_line(appdata, f"server thread: dirs ok (data={data_root})")
    except Exception:
        # 目录建不出来＝后端必死（典型：装进 Program Files 且无写权限）。
        # 旧版这段在 try 之外：PermissionError 静默杀掉线程，用户只看到永久
        # 停在启动页，且 startup.log 一个字都没有。
        log_line(appdata, "server thread FATAL preparing dirs:\n" + traceback.format_exc())
        if sys.platform == "win32":
            log_line(appdata, "hint: 数据目录随程序走（便携式）。若安装目录在 "
                              "C:\\Program Files 下，标准用户无权写入——请把应用装到用户目录"
                              "（如 D:\\AwesomeNovel），或以管理员身份运行。")
        _server_exited.set()
        return

    try:
        import uvicorn
        # GUI 模式下 sys.stdout/stderr 为 None，uvicorn 会崩溃
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w")

        # 设置环境变量 — 数据目录在安装目录下（便携）
        os.environ.setdefault("DATA_ROOT", str(data_root))

        # PyInstaller 打包后，设置前端 dist 与 reference 模板路径（按打包布局探测）
        res_root = get_resource_root()
        # 品牌单源（brand-name-single-source）：注入资源根供 backend/brand.py 定位
        # （uvicorn 字符串加载的 main:app 等后端模块无法自行探测打包布局）
        os.environ.setdefault("RESOURCE_ROOT", str(res_root))

        # ── S端 地址解析链：显式环境变量 > 发布期 release.json（CI 构建期烘焙）> 占位 ──
        # release.json 由打包工作流生成并随 datas 分发；本地开发没有它 → 行为与历史一致。
        # 注意 server_api 字段自 c-server-api-sync 起 env（release.json 烘焙）恒胜——启动会把 config.json 对齐到本值，手工改 config 会在下次 auth 调用被回滚（其余字段仍手工优先）。
        #
        # 读取必须走壳内 _load_release_json（json 直读），**不得 `from config import ...`**：
        # config 的 DATABASE_URL / SERVER_API_BASE 在 import 期求值，而下面的 env 注入段
        # 尚未跑——先导入＝CLIENT_VERSION 注入被旁路，库文件恒落 dev 哨兵名 novel-dev.db
        # （c-shell-release-env-order 判例：v0.25–v0.30 正式包全中）。config 的首次导入
        # 由此顺延到 uvicorn 线程（main:app 装载时），届时 env 已全部就绪。
        release = _load_release_json(res_root)

        def _env_with_release(name: str, key: str, fallback: str):
            # 冻结态＝烘焙恒为准：更新链会把上一版实例的 CLIENT_VERSION 等键经
            # 执行体环境链传染给新实例（v0.43 灰度跳实证——0.43 二进制自报 0.42，
            # c-relaunch-version-selfreport），继承 env 在打包产物上必须废弃。
            # 冻结判别式内联不引 helper：本函数源码行被 test_config_release 抽出
            # 到受限 globs 实跑（打包链防断链哨兵），呼患外部名字即 NameError。
            if getattr(sys, "frozen", False) or "__compiled__" in globals():
                os.environ[name] = release.get(key) or fallback
                return
            if not os.environ.get(name) and release.get(key):
                os.environ[name] = release[key]
            if not os.environ.get(name):
                os.environ[name] = fallback

        _env_with_release("SERVER_API_BASE", "server_api_base",
            os.environ.get("AI_NOVEL_SERVER_API", "https://your-cloudbase-app.com/api"))
        # S端 兜底基址：自定义域名解析偶发抖动时，call_server_api 自动切直连云托管
        _env_with_release("SERVER_API_FALLBACK", "server_api_fallback",
            os.environ.get("AI_NOVEL_SERVER_API_FALLBACK", ""))
        _env_with_release("PUBLIC_SERVER_API", "public_server_api",
            os.environ.get("AI_NOVEL_PUBLIC_SERVER_API", ""))
        # 会员/客服页门户源（c-package-public-endpoints）：auth_local 对齐消费；
        # 缺省空串＝本地开发无烘焙 → config 默认值不变
        _env_with_release("PORTAL_URL", "portal_url",
            os.environ.get("AI_NOVEL_PORTAL_URL", ""))
        # client-update-notify：版本自报 + 更新检测地址（主/兜底）。
        # 版本默认 dev（本地开发无烘焙 → update_check 跳过检测，行为同历史）；
        # 检测地址默认值与 CI Generate release.json 同源，仅烘焙缺键时兜底。
        _env_with_release("CLIENT_VERSION", "client_version",
            os.environ.get("AI_NOVEL_CLIENT_VERSION", "dev"))
        _env_with_release("CLIENT_UPDATE_URL", "client_update_url",
            os.environ.get("AI_NOVEL_CLIENT_UPDATE_URL",
                "https://www.awesomenovel.com/download/latest.json"))
        _env_with_release("CLIENT_UPDATE_URL_FALLBACK", "client_update_url_fallback",
            os.environ.get("AI_NOVEL_CLIENT_UPDATE_URL_FALLBACK",
                "https://ai-novel-test-d1ghsr86ra814c12c-1468883265.tcloudbaseapp.com/download/latest.json"))
        # c-version-build-info：构建信息（仅非 tag 构建烘入，缺省空串——空即 dev 态
        # 由 build_info 落 git 读取或 None）。依赖 config.RELEASE_OVERRIDE_KEYS
        # 白名单含 client_build_branch/client_build_commit，两处须同批改。
        _env_with_release("CLIENT_BUILD_BRANCH", "client_build_branch", "")
        _env_with_release("CLIENT_BUILD_COMMIT", "client_build_commit", "")
        # c-prompt-pack-delivery：提示词包验签公钥（常量定义见文件头；白名单须含 pack_pubkeys）
        _env_with_release("CLIENT_PACK_PUBKEYS", "pack_pubkeys", os.environ.get("AI_NOVEL_CLIENT_PACK_PUBKEYS", PROD_PACK_PUBKEYS))
        # c-silent-upgrade tasks 2.1：自动升级清单验签公钥（常量定义见文件头；白名单须含 update_pubkeys）
        _env_with_release("CLIENT_UPDATE_PUBKEYS", "update_pubkeys", os.environ.get("AI_NOVEL_CLIENT_UPDATE_PUBKEYS", PROD_UPDATE_PUBKEYS))

        frontend_dist = res_root / "frontend"
        if frontend_dist.exists():
            os.environ.setdefault("FRONTEND_DIST", str(frontend_dist))
        ref_dir = res_root / "reference"
        if ref_dir.exists():
            # config.py 的 REFERENCE_DIR 靠 __file__ 相对推导，冻结包对不上 datas 位置 → 显式注入
            os.environ.setdefault("REFERENCE_DIR", str(ref_dir))

        # 使用随机端口避免冲突
        port = random.randint(18000, 18999)

        # 保存端口号
        with open(appdata / "port.json", "w") as f:
            json.dump({"port": port}, f)

        log_line(appdata, f"starting uvicorn on port {port}")
        # backend-logging 单源：文件日志职责移交 backend/logging_setup（按天轮转＋
        # 保 5 天＋全诊断日志单目录 logs/）。壳层只注入目录并预挂——backend_dir 已在
        # sys.path（本线程前段插入），uvicorn.Config 构造前 setup_logging() 先行，
        # 连「main.py 自身语法错误」类导入期死亡都有文件可考（幂等标记与 backend
        # main.py 顶部的调用合一，双挂不可能）。
        os.environ.setdefault("AINOVEL_LOG_DIR", str(appdata / "logs"))
        try:
            from logging_setup import setup_logging as _setup_logging

            _backend_log_dir = _setup_logging()
            if _backend_log_dir:
                # 指针行（v0.30 真机「日志去哪了」判例）：startup.log 是现场必看的
                # 文件——在这里写明 app.log 的最终落点（回退发生过时不靠猜）。
                log_line(appdata, f"backend logs at: {_backend_log_dir}")
            else:
                log_line(appdata, "backend 文件日志未挂载（AINOVEL_LOG_OFF 或日志目录"
                                  f"全链不可写）——AINOVEL_LOG_DIR={os.environ.get('AINOVEL_LOG_DIR')}")
        except Exception:
            log_line(appdata, "logging_setup 预挂失败（backend 导入期会重试）：\n"
                              + traceback.format_exc())
        # log_config=None：uvicorn 跳过自带 dictConfig（stdout 在打包态已是 devnull）。
        # uvicorn 消息经 logging_setup 的 uvicorn 桥接进按天文件；级别 INFO（等同旧
        # 口径）：lifespan 进度（db_lifecycle / seeding / Application startup complete）
        # 是「后端就绪超时」类现场的核心判据。
        # 留句柄（shell-hang-hardening 2.1）：`uvicorn.run()` 一走到底、没有停止入口，关窗后
        # 就只能硬退。换成 Config+Server 后可在窗口关闭时先请它退出再收尾。
        # Server.run() 在非主线程同样跳过信号处理，行为与 run() 一致。
        global _server_handle
        _server_handle = uvicorn.Server(
            uvicorn.Config("main:app", host="127.0.0.1", port=port, log_config=None)
        )
        _server_handle.run()
    except Exception as e:
        # 启动期异常（uvicorn 绑定失败 / 导入炸 / lifespan 抛错）必须留全文
        log_line(appdata, f"server thread FATAL: {e!r}\n" + traceback.format_exc())
    finally:
        # 线程退出即置位：轮询线程据此提前判负（用户不用干等 60 秒超时）
        _server_exited.set()
        log_line(appdata, "server thread exited")


def _probe_backend(port: int) -> tuple[bool, str]:
    """打一次 /api/health，返回 (是否就绪, 失败分类)。

    分类是给「慢 vs 死」用的（2026-10-06 现场教训：uvicorn.log 空＋只写一句 timeout，
    没人分得清是导入慢还是死透了）：连接被拒＝uvicorn 还没开始监听（仍在导入 app）；
    已连接但无响应＝已监听、事件循环或 lifespan 还没吐出响应。"""
    import urllib.error
    import urllib.request

    try:
        resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2)
        if resp.status == 200:
            return True, ""
        return False, f"HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}（服务在、健康检查未过）"
    except urllib.error.URLError as e:
        # 注意：urllib 会把 socket 超时包成 URLError(reason=TimeoutError)——两条都要认
        reason = getattr(e, "reason", e)
        text = str(reason).lower()
        if isinstance(reason, TimeoutError) or "timed out" in text or "timeout" in text:
            return False, "已监听但暂无响应（lifespan/app 启动进行中）"
        if isinstance(reason, ConnectionRefusedError) or "refused" in text:
            return False, "连接被拒（uvicorn 尚未开始监听，多半还在导入 app）"
        return False, f"不可达（{reason}）"
    except TimeoutError:
        return False, "已监听但暂无响应（lifespan/app 启动进行中）"
    except Exception as e:  # noqa: BLE001 —— 探测只为分类，绝不外抛
        return False, f"无响应（{type(e).__name__}）"


def wait_for_server(appdata: Path, timeout: int = 15) -> int:
    """等待后端启动，返回端口号。超时返回 None；后端线程已退出则立即判负。

    等待期每 ~15 秒往 startup.log 打一行心跳（已等多久＋本次探测分类）——下次
    「后端就绪超时」现场据此一眼分清"慢"（仍在导入/启动）与"死"（端口不通且线程已退）。"""
    port_file = appdata / "port.json"
    start = time.time()
    last_beat = start
    last_note = "等待 port.json（后端尚未走到监听前）"

    while time.time() - start < timeout:
        port = None
        try:
            with open(port_file) as f:
                port = json.load(f)["port"]
        except Exception:
            port = None
        if port:
            ok, note = _probe_backend(port)
            if ok:
                return port
            last_note = note
        now = time.time()
        if now - last_beat >= 15:
            log_line(appdata, f"backend still starting… {int(now - start)}s（{last_note}）")
            last_beat = now
        # 后端线程已退出且健康检查未过 → 永不会就绪，立即失败（不然干等满超时）
        if _server_exited.is_set():
            return None
        time.sleep(0.5)
    return None


LOADING_HTML_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    background: linear-gradient(135deg, #1a1a2e 0%, #16213e 50%, #0f3460 100%);
    display: flex; justify-content: center; align-items: center;
    height: 100vh; font-family: -apple-system, sans-serif;
    flex-direction: column; color: #e0e0e0;
  }
  .spinner {
    width: 64px; height: 64px; border: 4px solid rgba(255,255,255,0.1);
    border-top-color: #64b5f6; border-radius: 50%;
    animation: spin 1s linear infinite; margin-bottom: 24px;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .title { font-size: 24px; font-weight: 600; margin-bottom: 8px; }
  .subtitle { font-size: 14px; color: #888; animation: pulse 2s ease-in-out infinite; }
  @keyframes pulse { 50% { opacity: 0.4; } }
</style>
</head>
<body>
  <div class="spinner"></div>
  <div class="title">__BRAND_NAME__</div>
  <div class="subtitle">正在启动…</div>
</body>
</html>"""


def loading_html() -> str:
    """splash 品牌名注入（brand-name-single-source）：CSS 含大量花括号，
    用占位符 replace 而非 format；注入失败回落字面量默认。"""
    name = "爱小说"
    try:
        name = _load_brand().BRAND_NAME or name
    except Exception:
        pass
    return LOADING_HTML_TEMPLATE.replace("__BRAND_NAME__", name)


def _read_tail(path: Path, limit: int = 1500) -> str | None:
    """读文件尾段；读不到返回 None（调用方决定兜底文案）。"""
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except Exception:
        return None


def _startup_log_candidates(appdata: Path) -> list[Path]:
    """startup.log 按写入侧同一回退链查找：logs/ → 运行目录根 → 系统临时目录。"""
    return [
        appdata / "logs" / "startup.log",
        appdata / "startup.log",
        Path(tempfile.gettempdir()) / APP_DIR_NAME / "startup.log",
    ]


def _backend_log_candidates(appdata: Path) -> list[Path]:
    """后端日志查找：logs/ 内最新一份按天文件（app.log / app.log.日期）优先，
    回退遗留 uvicorn.log（backend-logging 之前的现场，不删除）。"""
    candidates: list[Path] = []
    logs_dir = appdata / "logs"
    try:
        dated = sorted(
            (p for p in logs_dir.glob("app.log*") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ) if logs_dir.is_dir() else []
        candidates.extend(dated)
    except Exception:
        pass
    candidates.append(appdata / "uvicorn.log")
    return candidates


def write_error_page(appdata: Path, reason: str) -> Path:
    """写启动失败页（含壳层启动日志与后端按天日志尾段）并返回路径。

    backend-logging：全部日志在运行目录 logs/ 下；后端侧真实死因（导入炸/
    lifespan 抛错）在最新一份按天文件里——老现场回退遗留 uvicorn.log，不漏。"""
    import html

    blocks = []
    for kind, candidates in (
        ("startup.log", _startup_log_candidates(appdata)),
        ("后端日志（logs/ 最新）", _backend_log_candidates(appdata)),
    ):
        tail = None
        used: Path | None = None
        for candidate in candidates:
            tail = _read_tail(candidate)
            if tail is not None:
                used = candidate
                break
        blocks.append(
            f"<p style='margin:18px 0 6px;color:#9bb'>=== {html.escape(kind)}"
            f"{f'（{html.escape(str(used))}）' if used is not None else ''} ===</p>"
            "<pre style='white-space:pre-wrap;background:#0f3460;padding:16px;"
            "border-radius:8px;max-height:32vh;overflow:auto'>"
            + html.escape(tail if tail is not None else "（无此日志）") + "</pre>"
        )
    err_path = appdata / "error.html"
    err_path.write_text(
        "<html><head><meta charset='utf-8'></head><body "
        "style='font-family:-apple-system,sans-serif;padding:40px;"
        "background:#1a1a2e;color:#e0e0e0'><h2>" + html.escape(window_title())
        + " 启动失败</h2><p>" + html.escape(reason) + "</p>"
        "<p style='color:#9bb'>日志目录：" + html.escape(str(appdata / "logs"))
        + "（求诊请附其中最新两份文件）</p>"
        "<p style='color:#9bb'>浏览器兜底说明：用浏览器打开的应用依赖本程序运行（后端在本进程内）；"
        "关闭本程序后，那个页面会失去后端而不可用。</p>"
        "<p style='color:#9bb'>可调参数：" + html.escape(str(appdata / SHELL_CONFIG_NAME))
        + "（webview_args / backend_timeout / app_load_timeout）；"
        "装载挂死后下次启动自动进安全模式（删掉 "
        + html.escape(RENDER_HANG_MARKER) + " 可回默认渲染模式）。</p>"
        + "".join(blocks) + "</body></html>",
        encoding="utf-8",
    )
    return err_path


def _show_error(window, appdata: Path, reason: str) -> None:
    """把错误页装进窗口。UI 线程若已挂死，本调用会阻塞——调用方先落日志。"""
    err_path = write_error_page(appdata, reason)
    log_line(appdata, f"showing error page: {err_path}")
    window.load_url(err_path.as_uri())


def _open_in_browser_fallback(appdata: Path, port: int) -> None:
    """窗口侧故障时的最后兜底：系统默认浏览器打开本地应用。

    前端对 pywebview 原生桥探测不到即回退 HTTP（见 NativeBridge docstring），
    浏览器里功能面不变；只在窗口装载失败时触发，正常运行永不出现。"""
    url = f"http://127.0.0.1:{port}"
    try:
        import webbrowser

        opened = webbrowser.open(url)
        log_line(appdata, f"browser fallback: open({url}) -> {opened}")
    except Exception:
        log_line(appdata, "browser fallback failed:\n" + traceback.format_exc())


def check_backend_and_navigate(window, appdata, cfg: dict | None = None):
    """后台轮询，等后端就绪后跳转到应用页面。

    全函数受保护：旧版一旦这里抛异常（如窗口未 shown 时 load_url 抛
    WebViewException），线程静默死亡＝永久停在启动页且零日志——现场报告
    「长期卡在启动页」的最可疑形态。

    cfg：会话配置（main() 读好传入，避免二次读取出现两套口径）；缺省自读运行目录。"""
    try:
        cfg = load_shell_config(appdata) if cfg is None else cfg
        safe_mode = safe_mode_enabled(appdata, cfg)
        backend_timeout = cfg.get("backend_timeout") or _backend_timeout()
        port = wait_for_server(appdata, timeout=backend_timeout)
        if not port:
            # 两种判负要分开写：旧文案「timeout / server thread exited」被读成"线程退了"，
            # 把"还在导入"误诊成"启动崩了"（2026-10-06 现场两次误读）。
            if _server_exited.is_set():
                log_line(appdata, "backend NOT ready (server thread exited)")
            else:
                log_line(appdata,
                         f"backend NOT ready (timeout {backend_timeout}s；后端线程仍活着，"
                         "多半还在导入/启动中——明细见 logs/ 下按天日志 app.log 与上方心跳行)")
            _show_error(window, appdata, "后端启动超时或启动失败，请检查下面的日志：")
            return

        log_line(appdata, f"backend ready (port {port}), dispatching navigation...")
        window.load_url(f"http://127.0.0.1:{port}")
        log_line(appdata, "navigation dispatched; waiting for app page load...")

        # 装载看门狗：跳转已发出但应用页始终不装载（WebView 渲染进程挂死/窗口
        # 消息循环被卡）＝「长期停在启动页」的另一种形态。此时 UI 线程大概率
        # 已不响应、错误页也装不进去——所以先落日志、先打标记再谈兜底。
        load_timeout = cfg.get("app_load_timeout") or _app_load_timeout()
        # 切片等待（shell-hang-hardening 3.2）：死等 60 秒一声不吭的现场没法判读进度，
        # 每 10 秒落一行心跳——它同时也是"进程还活着"的证据（对比 hang-dump.txt 定冻结）。
        loaded = False
        waited = 0
        while waited < load_timeout:
            slice_s = min(10, load_timeout - waited)
            if window.events.loaded.wait(slice_s):
                loaded = True
                break
            waited += slice_s
            log_line(appdata,
                     f"app page still loading… {waited}s/{load_timeout}s（注入链未完成）")
        if loaded:
            log_line(appdata, "app page loaded")
            cancel_hang_dump()  # 装载成功即撤销 C 层 dump，长会话不再写盘
            contain_webview_children(appdata, "（装载后）")  # 第二拍：补上异步起的浏览器进程
            if safe_mode:
                log_line(appdata, "safe mode 生效（保留 render-hang.flag，后续启动仍走安全模式）")
            return
        log_line(appdata, f"app page NOT loaded in {load_timeout}s — UI/renderer hang suspected")
        flag_render_hang(appdata, f"app page NOT loaded in {load_timeout}s")
        # 自愈重启（任何情况下最多一轮）：守卫只认重启深度与用户显式 opt-out，
        # 不依赖「下一代会进安全模式」——标记写失败时那个前提不成立，会成重启环。
        frozen = bool(getattr(sys, "frozen", False))
        allowed = should_auto_relaunch(
            safe_mode=safe_mode,
            frozen=frozen,
            platform=sys.platform,
            already_relaunched=relaunch_depth_exceeded(),
            safe_mode_opted_out=("safe_mode" in cfg and not bool(cfg["safe_mode"])),
        )
        if allowed and relaunch_in_safe_mode(appdata):
            _exit_soon()
            return
        if not allowed and sys.platform == "win32" and frozen:
            log_line(appdata,
                     "auto relaunch 跳过：本进程已是重启代，或用户显式关闭了安全模式（最多一轮）")
        _open_in_browser_fallback(appdata, port)
        _show_error(window, appdata,
                    "界面加载超时（桌面窗口可能未响应），已尝试用浏览器打开。"
                    "注意：浏览器里打开的是本程序提供的本地页面，关闭本程序后该页面将不可用。"
                    "请把日志发给开发者：")
    except Exception:
        log_line(appdata, "check_backend_and_navigate FAILED:\n" + traceback.format_exc())
        try:
            _show_error(window, appdata, "启动过程异常，请把日志发给开发者：")
        except Exception:
            log_line(appdata, "error page fallback also failed:\n" + traceback.format_exc())


def _dump_dom_state(window, appdata) -> None:
    """autodrive 失败现场 DOM 摘要（hash/标题/关键元素计数）——判读不靠猜。"""
    try:
        js = (
            "(() => location.hash + ' | ' + (document.title || '') + "
            "' | mtab=' + document.querySelectorAll('.mtab').length + "
            "' | dock=' + document.querySelectorAll('[data-testid=\"aui2-dock\"]').length + "
            "' | textarea=' + document.querySelectorAll('textarea').length + "
            "' | login=' + (document.body.textContent || '').includes('登录'))()"
        )
        log_line(appdata, "autodrive DOM: " + str(window.evaluate_js(js)))
    except Exception:
        log_line(appdata, "autodrive DOM dump failed:\n" + traceback.format_exc())


def start_matrix_autodrive(window, appdata):
    """矩阵自动驱动线程（c-wkwebview-sse-sink-probe 诊断工装）。

    SSE_MATRIX_AUTODRIVE 置 1 才在——生产/日常启动恒不设＝零行为。跑复现矩阵
    （design D2）用：从壳层 evaluate_js 驱动**真产品链路**——点写作页签→往 dock
    输入框注入消息（React 受控框须走原型 value setter + input 事件，Playwright
    同款技法）→回车发送，chatApi→双端账本整链自己跑。合成事件 isTrusted=false，
    Sender 若拒绝合成回车，evaluate_js 返回 'no-send'，由 runner 判死换手动。

    env 契约（runner 注入）：
      SSE_MATRIX_MSG     消息文本（缺省给一条能触发 add_chapter 的）
      SSE_MATRIX_ROUNDS  轮数（缺省 1）
      SSE_MATRIX_WAIT    轮间等待秒（缺省 360——tool_gate 停车 300s+收口余量）
      SSE_MATRIX_BOOK    书 id——给则直跳 /novel/{id}（每轮冷装载，同 12-13 真机路径）
    """

    def _worker():
        try:
            import time as _t

            msg = os.environ.get("SSE_MATRIX_MSG") or "帮我新增一章《探针验证章》。"
            rounds = int(os.environ.get("SSE_MATRIX_ROUNDS") or "1")
            wait_s = float(os.environ.get("SSE_MATRIX_WAIT") or "360")
            book = os.environ.get("SSE_MATRIX_BOOK") or ""

            def _eval(js: str) -> str:
                # 安全带：瞬态 WebViewException（窗口事件竞态）不炸整轮，返回
                # 错误标记让轮询照常重试
                try:
                    return str(window.evaluate_js(js))
                except Exception as e:  # noqa: BLE001
                    return "eval-error: " + str(e)[:80]

            port = wait_for_server(appdata, timeout=60)
            if not port:
                log_line(appdata, "autodrive: backend NOT ready, abort")
                return
            # ① 先开任意页触发前端 boot＋useAuthHeal 自愈链。端口每启随机＝源每启
            # 全新，localStorage 首启必空——直跳书页会被 route guard 弹回登录页，
            # heal 写回 token 后也没人再导航（11:56 no-tab 实锤）。等 heal 完成
            # 再二次导航，guard 这次放行。
            window.load_url(f"http://127.0.0.1:{port}/")
            healed = False
            for _ in range(30):
                if _eval("(localStorage.getItem('auth_token') || '') ? 'healed' : 'not-yet'") == "healed":
                    healed = True
                    break
                _t.sleep(1)
            log_line(appdata, f"autodrive: auth heal {'ok' if healed else 'TIMEOUT'}")
            if not healed:
                return
            if book:
                # HashRouter（main.tsx）书页＝hash 段；且**不能**用 load_url 跳：
                # 纯 hash 变化的原生导航不触发 didFinishNavigation，pywebview 的
                # loaded 事件被清掉后不再置位 → 后续 evaluate_js 全部等 20s 抛
                # 「Main window failed to start」（12:02 实锤）。同文档改 hash
                # 交给 HashRouter 的 hashchange 处理，页面生命周期不断。
                _eval("window.location.hash = " + json.dumps(f"#/novel/{book}"))
                log_line(appdata, f"autodrive: hash-navigated to novel {book}")
            js_base = (
                "(() => {"
                "const tab = [...document.querySelectorAll('.mtab')]"
                ".find(el => (el.textContent || '').includes('写作'));"
                "if (tab) tab.click();"
                "return tab ? 'tab-ok' : 'no-tab';"
                "})()"
            )
            # ② 工作台渲染是异步的——tab 轮询出现再点，不赌固定 12s
            tab_ok = False
            for _ in range(20):
                if _eval(js_base) == "tab-ok":
                    tab_ok = True
                    break
                _t.sleep(1)
            log_line(appdata, f"autodrive: 写作 tab {'ok' if tab_ok else 'NOT FOUND'}")
            if not tab_ok:
                _dump_dom_state(window, appdata)
                return
            js_send = (
                "(() => {"
                "const box = document.querySelector('[data-testid=\"aui2-dock\"] textarea');"
                "if (!box) return 'no-input';"
                "box.focus();"
                "const setter = Object.getOwnPropertyDescriptor("
                "HTMLTextAreaElement.prototype, 'value').set;"
                "setter.call(box, " + json.dumps(msg) + ");"
                "box.dispatchEvent(new Event('input', {bubbles: true}));"
                "const opts = {key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true};"
                "box.dispatchEvent(new KeyboardEvent('keydown', opts));"
                "box.dispatchEvent(new KeyboardEvent('keyup', opts));"
                "return 'sent';"
                "})()"
            )
            # ③ 每轮发送前轮询输入框就位（页签切换后 dock 渐进挂载）
            for i in range(rounds):
                sent = False
                r = ""
                for _ in range(10):
                    r = _eval(js_send)
                    if r == "sent":
                        sent = True
                        break
                    _t.sleep(1)
                log_line(appdata, f"autodrive round {i + 1}/{rounds}: {r}")
                if not sent:
                    _dump_dom_state(window, appdata)
                    log_line(appdata, "autodrive: drive failed, stop (runner 换手动)")
                    return
                _t.sleep(wait_s)
            log_line(appdata, f"autodrive: all {rounds} rounds dispatched")
        except Exception:
            log_line(appdata, "autodrive FAILED:\n" + traceback.format_exc())

    threading.Thread(target=_worker, daemon=True).start()


def ensure_loading_page(appdata: Path) -> str:
    """把加载 HTML 写入本地文件，返回 file:// URL"""
    loading_path = appdata / "loading.html"
    loading_path.write_text(loading_html(), encoding="utf-8")
    return loading_path.as_uri()


class NativeBridge:
    """原生对话框桥（c-novel-export-roundtrip）——只暴露文件/目录选择，
    零数据面；前端经 window.pywebview.api 调用，探测不到即回退 HTTP。
    _window_ref 由 main() 在 create_window 之后注入。

    ⚠️ 窗口引用**必须**带下划线前缀：pywebview 枚举 js_api 的公开属性时会**递归**遍历
    非方法属性来收集可调用对象，而原生窗口对象整棵树（WinForms 控件 → WebView2 COM）
    走不通、还只能 UI 线程访问——现场（2026-10-06 用户机 pywebview.log）因此每次装载
    刷出成百上千条 `maximum recursion depth exceeded` / `E_NOINTERFACE` 错误。
    pywebview 的 `get_functions` 只跳过 `_` 前缀名，所以这个下划线不是风格问题。"""

    _window_ref = None

    def pick_folder(self):
        result = self._window_ref.create_file_dialog(webview.FOLDER_DIALOG)
        return result[0] if result else None

    def open_external(self, url: str):
        """系统默认浏览器打开外链（登录授权页等）。

        pywebview cocoa 只把「真实锚点点击」（WKNavigationTypeLinkActivated）转给
        系统浏览器，编程式 window.open 的 navigationType=Other 落空（cocoa.py
        createWebViewWith 判例，2026-10-07 Nuitka 包实测复现）——需要系统浏览器的
        跳转走本桥；仅放行 http/https。桥探测不到时前端回退 window.open
        （Windows 引擎下可达系统浏览器，行为不变）。"""
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            return False
        import webbrowser

        return bool(webbrowser.open(url))

    def quit_app(self):
        """「重启更新」确认后的关窗口（silent-upgrade P1 第二片）。

        destroy → GUI 循环退出 → main() 退出链尾部消费后端落的 pending.json
        （静默装新版并自动回）。⚠️ destroy 不触发页面 beforeunload——在途生成/
        未保存保护必须由前端按钮处理器先行完成（后端 /apply 成功是前置条件）。
        """
        self._window_ref.destroy()

    def pick_save_file(self, default_name: str = "", file_types=None):
        result = self._window_ref.create_file_dialog(
            webview.SAVE_DIALOG,
            save_filename=default_name or "",
            file_types=file_types or ("zip 文件 (*.zip)", "All files (*)"),
        )
        return result if isinstance(result, str) else (result[0] if result else None)

    def pick_open_file(self, file_types=None):
        result = self._window_ref.create_file_dialog(
            webview.OPEN_DIALOG,
            file_types=file_types or ("zip 文件 (*.zip)", "All files (*)"),
            allow_multiple=True,
        )
        return list(result) if result else []

    def open_folder(self, path: str):
        """在系统文件管理器中打开目录（下载成稿完成页出口）。

        Windows 必须用 os.startfile 且不判返回值——explorer 成功也常返回 exit 1，
        按 returncode 判定会假报失败；macOS/Linux 判 returncode。失败返回 False
        不抛（完成页仍显示完整路径，用户可自行前往）。
        """
        import subprocess
        import sys
        from pathlib import Path

        target = Path(path).expanduser() if path else None
        if not target or not target.is_dir():
            return False
        try:
            if sys.platform == "win32":
                import os

                os.startfile(str(target))
                return True
            cmd = ["open", str(target)] if sys.platform == "darwin" else ["xdg-open", str(target)]
            return subprocess.run(cmd, check=False).returncode == 0
        except Exception:
            return False

    def default_dirs(self):
        """常用位置快捷项（下载弹层）：系统文稿/桌面/下载里真实存在的目录。"""
        from pathlib import Path

        home = Path.home()
        names = {"文稿": "Documents", "桌面": "Desktop", "下载": "Downloads"}
        out = []
        for zh, en in names.items():
            p = home / en
            if p.is_dir():
                out.append({"label": zh, "path": str(p)})
        return out


# 模块级单例：main() 在 create_window 后注入 _window_ref（v0.15 曾漏掉本行，
# js_api=bridge 直接触发 NameError——GUI 启动即炸且 --smoke 测不到）
bridge = NativeBridge()


def _activate_to_front() -> str:
    """macOS 窗口呈现后自激活到前台，返回 "skipped"｜"front"｜"FAILED: <exc>"。

    后台来源（更新 runner 的 `open`、脚本、登录项恢复）拉起的新实例不抢焦点：
    pywebview 6.2.1 只 makeKeyAndOrderFront，macOS 14+ 后台启动的应用不会自行到前，
    窗口落在前台应用之后（或另一桌面空间）——用户体感＝「重启更新没拉起来」
    （2026-10-26 真机定案，换装拉起全绿却无人看见）。手动启动时系统本已授予前台，
    调用幂等无害，故无条件执行。非 darwin 一律跳过；AppKit 缺失/激活异常吞掉返回
    FAILED 串（结果由调用方落 startup.log，绝不阻断启动链）。
    """
    if sys.platform != "darwin":
        return "skipped"
    try:
        from AppKit import NSApplication

        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception as exc:  # 任何激活失败都只留痕不炸启动（调用方落 startup.log）
        return f"FAILED: {exc}"
    return "front"


def _window_origin(screen) -> tuple:
    """窗口初始位置＝主屏左上角（屏幕原点），返回 (x, y)，任何缺失/异常回退 (0, 0)。

    不传 x/y 时 Windows 走 CW_USEDEFAULT 级联——每次拉起错开一格，越弹越靠右下
    （用户采证：更新拉起的新窗落右下角）。pywebview 6.x Screen 有 x/y；5.x 只有
    resolution 元组（无位置信息）→ 按主屏原点 (0, 0)。恒不外抛（位置缺失不得
    阻断窗口创建）。底置任务栏下窗口高 height-60 天然不压（v1 不精算 workarea，
    侧/顶置任务栏属边缘态）；macOS 菜单栏遮挡由真机验收盯，必要时调用方加偏移。
    """
    try:
        return int(screen.x), int(screen.y)
    except Exception:  # 5.x 仅 resolution 元组／无屏信息——回退主屏原点 (0, 0)
        return 0, 0


def _is_frozen() -> bool:
    """打包产物判别（与 get_install_dir 同式）：PyInstaller frozen 或 Nuitka compiled。"""
    return getattr(sys, "frozen", False) or "__compiled__" in globals()


_BAKED_ENV_KEYS = frozenset({
    "CLIENT_VERSION", "CLIENT_UPDATE_URL", "CLIENT_UPDATE_URL_FALLBACK",
    "SERVER_API_BASE", "SERVER_API_FALLBACK", "PUBLIC_SERVER_API", "PORTAL_URL",
})


def _without_baked_env(env: dict) -> dict:
    """剥掉烘焙派生键后的环境副本：执行体链不得把上一版实例的版本值传给新实例。

    v0.43 灰度跳实证——CLIENT_VERSION 经 mac runner/`open` 传染，新 0.43 实例
    自报 0.42。其余键（PATH、SystemRoot 等系统键）原样保留；入参不被修改。
    """
    return {k: v for k, v in env.items() if k not in _BAKED_ENV_KEYS}


def restore_macos_context_menu() -> str:
    """mac 右键菜单恢复（c-chat-copy）：pywebview 的 cocoa 实现在非 debug 态把
    上下文菜单整个清空（webview/platforms/cocoa.py willOpenMenu_withEvent_ →
    removeAllItems）——WebView 里选中文字后右键无任何菜单，复制入口断绝；
    Cmd+C 虽有壳层 keyDown 兜底，但无可见入口用户无从知晓。

    做法：运行时替换该回调——清空后装配标准编辑项（剪切/拷贝/粘贴/全选），
    nil-target action 由 AppKit 沿 responder 链路由到 WKWebView 自身（壳层
    keyDown 的 responder.copy_ 实证该链路通）。非 darwin / 平台模块缺失 /
    类结构不符 → 原样跳过零副作用；返回值由调用方落 startup.log 留痕
    （'ok' / 'skip: 原因' / 'fail: traceback'）。
    """
    if sys.platform != "darwin":
        return "skip: not darwin"
    try:
        from webview.platforms import cocoa  # 平台模块仅 darwin 可导入（Linux CI 无 AppKit）
        import AppKit
    except Exception:
        return "skip: cocoa module unavailable"
    try:
        if getattr(cocoa.BrowserView, "WebKitHost", None) is None:
            return "skip: WebKitHost not found"

        def _will_open_menu(self, menu, event):  # noqa: ARG001 — ObjC 回调签名
            menu.removeAllItems()
            # macOS 简体中文系统菜单标准词；action 走 responder 链，无选中时为无害 no-op
            for title, action, key in (
                ("剪切", "cut:", "x"),
                ("拷贝", "copy:", "c"),
                ("粘贴", "paste:", "v"),
                ("全选", "selectAll:", "a"),
            ):
                menu.addItem_(
                    AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
                )

        cocoa.BrowserView.WebKitHost.willOpenMenu_withEvent_ = _will_open_menu
        return "ok"
    except Exception:
        return "fail:\n" + traceback.format_exc()


def main():
    """主入口"""
    runtime_dir = get_runtime_dir()
    try:
        runtime_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass  # log_line 自带临时目录兜底

    # CI 冒烟模式：不起 GUI，直接跑后端（uvicorn.run 阻塞），供打包验证脚本轮询
    # /api/health + 断言前端被服务。headless runner 上可靠，也方便本地快速验证打包后端。
    if "--smoke" in sys.argv:
        start_server()
        return

    # 本机版本进启动日志（2026-10-26 灰度验收现场：装完 0.41 后「拉起的是哪个版
    # 本」只能靠肉眼对角标，startup.log 只有 webview2 版本没有自家版本，悬案无法
    # 回放）。此时 env 注入尚未发生，直读 release.json 与 start_server 的注入链
    # 同序（env CLIENT_VERSION > 烘焙 > AI_NOVEL_CLIENT_VERSION > dev）。
    release_at_boot = _load_release_json(get_resource_root())
    if _is_frozen():
        # 冻结态＝烘焙恒为准（env 传染判例同上）：继承的 CLIENT_VERSION 不可信。
        client_version_at_boot = release_at_boot.get("client_version") or "dev"
    else:
        client_version_at_boot = (os.environ.get("CLIENT_VERSION")
                                  or release_at_boot.get("client_version")
                                  or os.environ.get("AI_NOVEL_CLIENT_VERSION") or "dev")
    log_line(runtime_dir, "shell main() entered: version=%s exe=%s frozen=%s data_dir=%s runtime_dir=%s"
             % (client_version_at_boot, sys.executable, getattr(sys, "frozen", False),
                get_install_dir(), runtime_dir))
    # 安装目录指针（c-update-fail-safe §4.1）：安装器目录预填的第一优先来源；
    # 仅冻结态写（dev 态写指针会把仓库目录冒充成「上次安装位置」）。
    if _is_frozen():
        _write_install_dir_pointer(runtime_dir)

    # 调参文件与安全模式（shell-render-resilience）：必须在 create_window 之前——
    # WebView2 环境每次进程只建一次，事后再设参数无效。
    cfg = load_shell_config(runtime_dir, legacy_dir=_legacy_runtime_dir(runtime_dir))
    safe_mode = safe_mode_enabled(runtime_dir, cfg)
    args = webview_browser_args(cfg, safe_mode)
    apply_webview_args(args)
    attach_pywebview_log(runtime_dir)
    # C 层看门狗先架上：GUI 初始化/注入都是可能停摆的段（2026-10-06 现场就停在注入段），
    # 装载成功后 cancel_hang_dump 撤销
    arm_hang_dump(runtime_dir)
    if (runtime_dir / SHELL_CONFIG_NAME).exists():
        log_line(runtime_dir, f"shell.json 生效：{cfg}")
    log_line(runtime_dir, "webview: safe_mode=%s args=%r webview2=%s"
             % (safe_mode, args, webview2_version() or "unknown"))
    if safe_mode:
        log_line(runtime_dir,
                 f"safe mode 说明：删除 {runtime_dir / RENDER_HANG_MARKER} 可回到默认渲染模式")

    # 清陈旧端口文件：port.json 只应来自本次运行。旧值残留时（上一实例未退干净/
    # 上次启动崩在半途）健康轮询会连上前一个进程并据此跳转，多开场景直接卡启动页。
    try:
        (runtime_dir / "port.json").unlink(missing_ok=True)
    except Exception:
        log_line(runtime_dir, "stale port.json cleanup failed:\n" + traceback.format_exc())

    # 静默安装收尾对拍（先于建窗与后端启动：applied 记账先于任何状态查询）
    try:
        _reconcile_pending(runtime_dir)
    except Exception:
        log_line(runtime_dir, "auto-update: reconcile FAILED:\n" + traceback.format_exc())

    # 把加载页写入本地文件
    loading_url = ensure_loading_page(runtime_dir)

    # 先弹出 pywebview 窗口显示加载动画
    # 自适应屏幕分辨率（跨平台：webview.screens 而非 ctypes.windll.user32）
    try:
        screen = webview.screens[0]
        win_x, win_y = _window_origin(screen)
        if hasattr(screen, "width"):  # pywebview 6.x
            win_w = screen.width - 80
            win_h = screen.height - 60
        else:  # pywebview 5.x 的 Screen 只有 resolution 元组
            win_w = screen.resolution[0] - 80
            win_h = screen.resolution[1] - 60
    except Exception:
        win_w, win_h = 1400, 900
        win_x, win_y = 0, 0

    try:
        window = webview.create_window(
            title=window_title(),
            url=loading_url,
            x=win_x,
            y=win_y,
            width=win_w,
            height=win_h,
            min_size=(1024, 680),
            resizable=True,
            text_select=True,
            js_api=bridge,
        )
    except Exception:
        # WebView2 运行时缺失等 GUI 初始化炸点：没有窗口可显示，日志是唯一留痕
        log_line(runtime_dir, "create_window FAILED:\n" + traceback.format_exc())
        return
    bridge._window_ref = window
    # WebView2 子树收口（第一拍）：浏览器进程异步起，这里先扫一次，装载成功后再补一次
    contain_webview_children(runtime_dir, "（建窗后）")

    # 「窗口真的显示了」——UI 挂死类报告的第一分界（有这行＝窗口活了，
    # 之后卡住都发生在导航/装载段；没这行＝GUI 初始化段就没起来）
    def _on_window_shown(*_args, **_kwargs):
        log_line(runtime_dir, "window shown")
        _act = _activate_to_front()
        if _act == "front":
            log_line(runtime_dir, "window activated (front)")
        elif _act != "skipped":
            log_line(runtime_dir, "window activate " + _act)

    try:
        window.events.shown += _on_window_shown
    except Exception:
        log_line(runtime_dir, "register shown handler failed:\n" + traceback.format_exc())

    # 后台启动后端
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    log_line(runtime_dir, "server thread started")

    # 后台轮询，等后端就绪后跳转（cfg 由本次读取传入，避免两处读到不同结果）
    threading.Thread(
        target=check_backend_and_navigate,
        args=(window, runtime_dir, cfg),
        daemon=True,
    ).start()

    # 矩阵自动驱动（c-wkwebview-sse-sink-probe）：诊断工装，env 不设恒零行为
    if os.environ.get("SSE_MATRIX_AUTODRIVE") == "1":
        log_line(runtime_dir, "matrix autodrive enabled (diagnostic build tooling)")
        start_matrix_autodrive(window, runtime_dir)

    # mac 右键菜单恢复（c-chat-copy）：pywebview 非 debug 态清空右键菜单——复制入口
    # 断绝。必须在 start() 前打补丁：cocoa 平台模块此刻多半还没进 sys.modules
    # （pywebview 只急导 webview.guilib，platforms.cocoa 由 start 内 initialize() 才导），
    # 补丁自己的 import 完成首导并落缓存，start 随后拿到同一模块对象——类属性替换即生效。
    log_line(runtime_dir, "context-menu patch: " + restore_macos_context_menu())
    try:
        webview.start(debug=False)
    except Exception:
        log_line(runtime_dir, "webview.start FAILED:\n" + traceback.format_exc())
    else:
        log_line(runtime_dir, "GUI loop exited (window closed)")

    # 退出硬化（shell-hang-hardening 2.2）：pywebview 的注入/DOM 回调/bridge 调用三处线程
    # 都是**非 daemon**（webview/util.py:243/303/335）——一旦卡住，解释器退出时的
    # `threading._shutdown()` 会 join 它们 → 进程残留在任务管理器、并长期占着数据目录句柄
    # （2026-10-06 现场"僵尸实例"即此形态）。所以：先给后端一个有界收尾，再无条件下线。
    # 边界：只覆盖"GUI 循环已退出/启动失败"这两支；GIL 被原生调用占死的冻结形态连
    # threading.Timer 都跑不到，不在本兜底担保范围内（靠 3.3 的 hang dump 取证）。
    cancel_hang_dump()
    graceful = stop_server_gracefully()
    log_line(runtime_dir, f"backend shutdown: graceful={graceful}；强制退出收尾（不留残留进程）")
    try:
        apply_pending_update(runtime_dir)
    except Exception:
        # apply 段任何异常都不改退出语义：最坏＝这次不更新，下次再来
        log_line(runtime_dir, "auto-update: apply pending FAILED:\n" + traceback.format_exc())
    _force_exit(0)


# ── silent-upgrade P1 第二片：退出链尾部消费「重启更新」pending ────────────────
# 契约（评审 §4.3）：后端 /apply 落 pending.json（version/file/sha256/relaunch/issued_at），
# 唯一属主＝后端写、壳层只读；本函数在 uvicorn 线程收尾之后、os._exit 之前执行。
# 安装执行走 detached PowerShell runner（等本进程死透→同步跑安装器→退出码留痕）：
# lab 真机 V-1 验收形态本来就是「应用完全退出后」跑安装器，生产链此前把「等退出」
# 交给竞态（Popen 后立刻 os._exit，赌 Inno 初始化更慢）——v0.35→0.36 真机翻车
# （2026-10-20）：安装器尚未把 exe 换掉就有旧形态窗口把用户接回 0.35，「点了重启
# 还是旧版」。runner 把「先死透再装」变成结构保证：Inno 的 [Run] 自动拉起只在
# 安装成功后发生，任何被拉起的窗口必然是新 exe；装失败＝不拉起，回 pending 重试
# ＋手动链，绝不弹回旧版当没事。
# 闸：TTL 10 分钟（「点了重启却拖着不关」不构成偷装后门）＋sha256 复验＋平台分派
# （Windows＝Inno＋PS runner；macOS＝DMG 挂载＋bundle 原子换装＋bash runner，
# c-mac-autoupdate；其余平台留 pending 不动手回手动链）。
_PENDING_TTL_SECONDS = 600.0
_PENDING_MAX_ATTEMPTS = 2
# c-update-fail-safe：runner 启动确认（有界等待）。PowerShell 冷启动 ~1s；默认 3s 内
# 看不到 `runner: started` 即视为执行体被拦/静默死，退出链回退直接安装（design §2）。
# 测试可 monkeypatch 缩短；100ms 轮询节奏与设计稿一致。
_RUNNER_START_TIMEOUT_SECONDS = 3.0
_RUNNER_START_POLL_SECONDS = 0.1


def _sha256_of_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _mark_dispatch(runner_log: Path, version: str, attempt: int) -> None:
    """派发标记：回读分段的锚点（界定「最近一次尝试」尾段的起点）。

    installer-runner.log 跨版本永久追加（清扫白名单保留、成功路径也不删）而
    pending.attempts 每版重置——没有锚点，计数推断会把上一版本的 started/exit
    张冠李戴到本次。写入失败不阻断派发（标记缺失时回读退化为全文件口径）。
    """
    try:
        with open(runner_log, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} runner: dispatched "
                    f"(version={version} attempt={attempt})\n")
    except OSError:
        pass


def _read_last_attempt(runner_log: Path, attempts: int) -> dict:
    """执行日志回读（最近一次尝试＝最后一个派发标记之后的尾段）。

    installer-runner.log 跨版本永久追加而 attempts 每版重置——计数推断会把上一版
    本的行张冠李戴到本次，故按派发标记（`runner: dispatched`，退出链 spawn 前追加）
    分段取末段：尾段有 `runner: started`＝本格式执行体已运行；尾段仅有结束行＝旧格
    式 runner 已运行（0.39 及以前无启动痕，过渡臂）；尾段两无＝派发未执行（含执行
    体又静默死的复发与 spawn 双失败）。退出码取尾段最后一个结束行（Windows
    `installer_exit=`；macOS `install_ok=` 1/0 → 0/1）。标记缺失（历史日志/写标记
    失败）＝退化为全文件口径。attempts==0＝从未派发。
    """
    import re

    try:
        text = runner_log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    marker = text.rfind("runner: dispatched")
    if marker != -1:
        text = text[marker:]
    started = "runner: started" in text
    win_exits = re.findall(r"installer_exit=(-?\d+)", text)
    mac_oks = re.findall(r"install_ok=(\d)", text)
    ran = attempts >= 1 and (started or bool(win_exits or mac_oks))
    exit_code = None
    if ran:
        if win_exits:
            exit_code = int(win_exits[-1])
        elif mac_oks:
            exit_code = 0 if mac_oks[-1] == "1" else 1
    return {"runner_started": ran, "installer_exit": exit_code}


def _record_last_attempt(data_root: Path, runtime_dir: Path, pending: dict) -> None:
    """失败可见（最小面）：回读三态落 startup.log＋last-install-attempt.json。

    纯诊断记录：任何失败都不阻断主链；tmp+rename 原子写（后端随时读）。「暂不」
    清扫会把它随版本一起扫掉——记录随该版本放弃，语义可接受。
    """
    try:
        attempts = int(pending.get("attempts") or 0)
        readback = _read_last_attempt(
            data_root / "updates" / "installer-runner.log", attempts)
        record = {"version": str(pending.get("version") or ""),
                  "attempts": attempts,
                  "recorded_at": time.time(),
                  **readback}
        path = data_root / "updates" / "last-install-attempt.json"
        tmp = path.with_name("last-install-attempt.json.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        log_line(runtime_dir,
                 "auto-update: last install attempt for v{v}: attempts={a} "
                 "started={s} exit={e}".format(v=record["version"], a=attempts,
                                               s=readback["runner_started"],
                                               e=readback["installer_exit"]))
    except Exception:
        log_line(runtime_dir, "auto-update: last attempt record FAILED:\n"
                 + traceback.format_exc())


def _reconcile_pending(runtime_dir: Path) -> None:
    """启动期对拍（静默安装的收尾裁判，10-15 评审 P2-6/P1-1）：

    - pending.version == 本机烘焙版本 → 安装已成功：写 applied 记账＋清 pending
      ＋清 last-install-attempt.json（过期失败记录不得常驻诊断面误报；
      「已自动更新」一次笛与 marker 语义由此获得事实依据，先斩后奏消除）；
    - pending.version != 本机版本 → 安装未完成：保留标记，日志声明
      「下次退出链重跑」（重试上限见 apply 段），用户看到的仍是旧版＋旧数据；
      同时回读执行日志三态落 startup.log＋last-install-attempt.json——
      「点了重启后安装未发生/未成功」对排障方可观察（c-update-detached-ps-fix）。
    """
    data_root = get_install_dir() / "data"
    pending_path = data_root / "updates" / "pending.json"
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(pending, dict) or not pending.get("version"):
        return
    release = _load_release_json(get_resource_root())
    current = str(release.get("client_version") or "dev")
    if str(pending["version"]) == current:
        try:
            marker = data_root / "updates" / "applied.json"
            marker.write_text(
                json.dumps({"version": current, "applied_at": time.time()},
                           ensure_ascii=False), encoding="utf-8")
            pending_path.unlink(missing_ok=True)
            (data_root / "updates" / "last-install-attempt.json").unlink(missing_ok=True)
            log_line(runtime_dir, f"auto-update: applied v{current} confirmed (reconcile)")
            # 快照清理（c-update-fail-safe §3.4）：新版首次运行确认后删 rollback/<版本>；
            # 「装完但新版没起来」时快照保留，下次退出链仍可用
            try:
                import shutil

                snap = _rollback_root() / str(pending["version"])
                if snap.is_dir():
                    shutil.rmtree(snap, ignore_errors=True)
                root = _rollback_root()
                if root.is_dir() and not any(root.iterdir()):
                    root.rmdir()
                # ignore_errors=True 会吞掉删除失败——按「还在不在」如实记日志
                if snap.exists():
                    log_line(runtime_dir,
                             f"auto-update: rollback snapshot v{pending['version']} "
                             "cleanup failed")
                else:
                    log_line(runtime_dir,
                             f"auto-update: rollback snapshot v{pending['version']} cleaned")
            except OSError:
                log_line(runtime_dir, "auto-update: rollback snapshot cleanup failed")
        except OSError:
            log_line(runtime_dir, "auto-update: reconcile marker write failed")
    else:
        log_line(runtime_dir, f"auto-update: install not confirmed "
                              f"(pending v{pending['version']} vs local {current}), "
                              "kept for retry at next exit")
        _record_last_attempt(data_root, runtime_dir, pending)


def _ps_single_quoted(text: str) -> str:
    """PowerShell 单引号字面量转义（内部单引号翻倍）——用户名带撇号路径不掉链。"""
    return "'" + str(text).replace("'", "''") + "'"


def _append_runner_marker(runner_log: Path, text: str) -> None:
    """向执行日志追加一行 runner 标记（写失败不阻断派发）。"""
    try:
        with open(runner_log, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} runner: {text}\n")
    except OSError:
        pass


def _runner_started_since_dispatch(runner_log: Path) -> bool:
    """最近一次派发标记之后是否出现 `runner: started`（历史行不冒充本次）。

    与 `_read_last_attempt` 同一分段口径：跨版本永久追加的执行日志按
    `runner: dispatched` 取末段，避免上一版本的 started 行把本次误判为已启动。
    """
    try:
        text = runner_log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    marker = text.rfind("runner: dispatched")
    segment = text[marker:] if marker != -1 else text
    return "runner: started" in segment


def _wait_runner_started(runner_log: Path, timeout: float, interval: float) -> bool:
    """有界等待 runner 启动痕（默认 3s、100ms 节奏）；超时返回 False。"""
    deadline = time.monotonic() + max(timeout, 0.0)
    while True:
        if _runner_started_since_dispatch(runner_log):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(max(interval, 0.01))


def _spawn_installer_direct(installer_argv: list[str], runner_log: Path,
                            runtime_dir: Path, reason: str) -> None:
    """回退：直接 detached 拉起安装器（runner 不可创建/未启动时）。

    参数与闸门完全一致；双处留痕（执行日志 `runner_fallback=direct`＋startup.log）。
    DETACHED_PROCESS=0x8（GUI 子系统安装器对无控制台免疫；getattr 仅为 POSIX 导入
    安全，兜底用字面 Win32 常量——值不随平台漂移，测试可对拍）。
    """
    import subprocess

    _append_runner_marker(runner_log, f"runner_fallback=direct ({reason})")
    log_line(runtime_dir, f"auto-update: fallback to direct installer ({reason})")
    subprocess.Popen(
        installer_argv, close_fds=True,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0x8)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200),
    )


def _install_runner_script(parent_pid: int, installer_argv: list[str], runner_log: Path,
                           *, version: str, install_dir: Path, rollback_root: Path,
                           exe_name: str, headless: bool) -> str:
    """runner 脚本文本：等旧进程死透→快照→跑安装器（失败重试一次）→验收/回滚→留痕。

    c-update-fail-safe 批二（§3）：快照只复制程序树（排除 data\\/logs\\，书稿永不
    复制）到 rollback\\<目标版本>；安装验收＝退出码 0 且主程序存在非空；失败重试一次
    仍不行→从快照 /MIR 恢复程序树（同排除）并给出用户可见失败说明（桌面 txt＋
    MessageBox；headless 环境只写文件）。三段留痕与 tail 判读口径不变。
    """
    flags = " ".join(_ps_single_quoted(a) for a in installer_argv[1:])
    return "\n".join([
        "$ErrorActionPreference = 'Stop'",
        f"$parent = {int(parent_pid)}",
        f"$installer = {_ps_single_quoted(installer_argv[0])}",
        f"$log = {_ps_single_quoted(str(runner_log))}",
        f"$version = {_ps_single_quoted(version)}",
        f"$installDir = {_ps_single_quoted(str(install_dir))}",
        f"$rollbackRoot = {_ps_single_quoted(str(rollback_root))}",
        f"$exeName = {_ps_single_quoted(exe_name)}",
        f"$headless = {1 if headless else 0}",
        # 日志函数：Add-Content 逐行 SilentlyContinue——日志写失败绝不改动主链状态
        ("function Write-RunnerLog([string]$m) { Add-Content -Path $log -Value "
         "(\"{0} runner: {1}\" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) "
         "-ErrorAction SilentlyContinue }"),
        # 启动痕（第一判据）：必须早于任何等待（等待前 $log 已赋值）
        "Write-RunnerLog (\"started (runner_pid={0} parent={1})\" -f $PID, $parent)",
        # 终局痕（第三判据）：无论成功/失败/异常，finally 必写 finished
        "$status = 'runner_error'",
        "$code = 1",
        "$detail = ''",
        "$installedVersion = ''",
        "$retry = 0",
        "try {",
        "  $w0 = Get-Date",
        "  Wait-Process -Id $parent -Timeout 60 -ErrorAction SilentlyContinue",
        "  $waitMs = [int]((Get-Date) - $w0).TotalMilliseconds",
        "  $parentAlive = [bool](Get-Process -Id $parent -ErrorAction SilentlyContinue)",
        # 安装前快照（程序树；data\\/logs\\ 永不复制）——失败即放弃静默安装
        "  $winDir = $env:WINDIR",
        "  if (-not $winDir) { $winDir = 'C:\\Windows' }",
        "  $robo = Join-Path $winDir 'System32\\Robocopy.exe'",
        "  if (-not (Test-Path $robo)) { $robo = 'robocopy.exe' }",
        "  $exclude = @('/XD', (Join-Path $installDir 'data'), (Join-Path $installDir 'logs'))",
        "  $snap = Join-Path $rollbackRoot $version",
        "  New-Item -ItemType Directory -Force -Path $rollbackRoot | Out-Null",
        ("  & $robo $installDir $snap '/MIR' @exclude '/NFL' '/NDL' '/NJH' '/NJS' '/NP' "
         "'/R:1' '/W:1' | Out-Null"),
        "  $snapCode = $LASTEXITCODE",
        "  if ($snapCode -ge 8) {",
        "    $status = 'snapshot_failed'",
        "    $code = 1",
        "    $detail = \"snapshot robocopy=$snapCode\"",
        "  } else {",
        "    Write-RunnerLog (\"snapshot_ready (snap={0} robocopy={1})\" -f $snap, $snapCode)",
        "    $t0 = Get-Date",
        "    while ($true) {",
        ("      Write-RunnerLog (\"installer_start (attempt={0} installer={1})\" "
         "-f ($retry + 1), $installer)"),
        "      $code = 1",
        "      try {",
        # 必须接管道：Inno 安装器是 GUI 子系统，PowerShell 对 GUI 程序默认丢后台
        # 不等（NativeCommandProcessor），$LASTEXITCODE 会停留在上一条快照
        # robocopy 的旧值。2026-11-28 生产实锤：快照 robocopy=1 被当成安装器退出码，
        # 每台 Windows 自动更新都被判失败→重试（双开安装器）→快照回滚。
        f"        & $installer {flags} | Out-Null",
        "        $code = $LASTEXITCODE",
        "        if ($null -eq $code) { $code = 1 }",
        "      } catch {",
        "        $code = 1",
        "        $detail = $_.Exception.Message",
        "      }",
        # 已装版本诊断（只读）：退出码之外再给出「盘上现在是什么版本」，
        # 「装完了但退出码非 0」与「根本没装」事后可判读（不影响验收判据）。
        "      $installedVersion = ''",
        ("      try { $installedVersion = (Get-Content (Join-Path $installDir "
         "'_internal\\release.json') -Raw -ErrorAction Stop | ConvertFrom-Json)"
         ".client_version } catch {}"),
        ("      $exeItem = Get-Item (Join-Path $installDir $exeName) "
         "-ErrorAction SilentlyContinue"),
        ("      if (($code -eq 0) -and $exeItem -and ($exeItem.Length -gt 0)) "
         "{ $status = 'ok'; break }"),
        "      if ($retry -ge 1) { break }",
        "      $retry += 1",
        "    }",
        "    $secs = [int]((Get-Date) - $t0).TotalSeconds",
        "    if ($status -ne 'ok') {",
        ("      & $robo $snap $installDir '/MIR' @exclude '/NFL' '/NDL' '/NJH' '/NJS' "
         "'/NP' '/R:1' '/W:1' | Out-Null"),
        "      $restoreCode = $LASTEXITCODE",
        ("      if ($restoreCode -lt 8) { $status = 'rollback_restored' } else { "
         "$status = 'rollback_failed'; if (-not $detail) { "
         "$detail = \"restore robocopy=$restoreCode\" } }"),
        "    }",
        ("    Write-RunnerLog (\"wait_ms={0} parent_alive_after_wait={1} installer_exit={2} "
         "install_seconds={3} retry={4} installed_version={5}\" "
         "-f $waitMs, $parentAlive, $code, $secs, $retry, $installedVersion)"),
        "  }",
        "} catch {",
        "  $status = 'runner_exception'",
        "  $code = 1",
        "  $detail = $_.Exception.Message",
        "} finally {",
        "  if ($status -ne 'ok') {",
        "    $ts = Get-Date -Format 'yyyyMMdd-HHmmss'",
        "    $dataDir = Join-Path $installDir 'data'",
        ("    $msg = \"版本: $version`n状态: $status`n退出码: $code`n错误: $detail`n"
         "已装版本: $installedVersion`n数据目录: $dataDir`n安装日志: $log`n"
         "手动下载: https://www.awesomenovel.com/download/\""),
        ("    try { $desk = [Environment]::GetFolderPath('Desktop'); Set-Content -Path "
         "(Join-Path $desk \"爱小说更新失败-$ts.txt\") -Value $msg -Encoding UTF8 "
         "-ErrorAction SilentlyContinue } catch {}"),
        ("    if ($headless -ne 1) { try { Add-Type -AssemblyName System.Windows.Forms; "
         "[System.Windows.Forms.MessageBox]::Show($msg, '爱小说更新失败', 'OK', 'Error') "
         "| Out-Null } catch {} }"),
        "  }",
        ("  Write-RunnerLog (\"finished (status={0} exit={1} retry={2} error={3})\" "
         "-f $status, $code, $retry, ($detail -replace '\\r?\\n', ' '))"),
        "}",
        "exit $code",
    ])


def _spawn_install_runner(parent_pid: int, installer_argv: list[str],
                          runner_log: Path, runtime_dir: Path, *,
                          version: str, install_dir: Path, rollback_root: Path,
                          exe_name: str, headless: bool) -> None:
    """detached PowerShell runner：接管「先退出再安装」的时序（见文件尾段注释）。

    runner 必须是 {app} 之外的程序（安装器要覆写 {app} 里的每个文件，runner 自己
    住在安装器里面就自锁了）——Windows PowerShell 5.1 系统自带，优先取全路径防
    PATH 劫持。
    创建形态＝CREATE_NO_WINDOW（无窗口但有控制台）：powershell.exe 属控制台子系统，
    DETACHED_PROCESS（无控制台可攀又禁新建）会让引擎初始化完成后静默死、脚本零执行
    （2026-10-24 生产 0.37→0.38、0.38→0.39 两跳同签名事故，WMI CreateFlags 对照
    实验定罪）；-WindowStyle Hidden 留在 argv 不变（对隐藏控制台无害，已实证）。
    spawn 失败（进程未建出）＝回退直接 detached 拉起安装器——有代价的降级（失去
    等尸保证，时序由安装器 [Run] 背书），仅限执行体无法创建时启用；回退再失败才
    上抛（main 兜底留日志，attempts 不递增，pending 留给下次退出链重试）。
    """
    import base64
    import subprocess

    script = _install_runner_script(
        parent_pid, installer_argv, runner_log,
        version=version, install_dir=install_dir, rollback_root=rollback_root,
        exe_name=exe_name, headless=headless)
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    ps_exe = (Path(os.environ.get("WINDIR", r"C:\Windows"))
              / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.Popen(
            [str(ps_exe) if ps_exe.exists() else "powershell.exe",
             "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
             "-EncodedCommand", encoded],
            close_fds=True, creationflags=no_window | new_group,
            env=_without_baked_env(os.environ),
        )
    except OSError as exc:
        # 执行体建不出来：回退直连（有代价的降级，仅此一路；回退再失败才上抛）
        _spawn_installer_direct(
            installer_argv, runner_log, runtime_dir, f"spawn failed: {exc}")
        return
    log_line(runtime_dir,
             "auto-update: runner spawned "
             f"(pid={getattr(proc, 'pid', '?')}), waiting for started marker")
    # c-update-fail-safe：有界等待启动痕——「进程建出」≠「脚本真的在跑」（2026-10-24
    # DETACHED_PROCESS 形态即引擎初始化后静默死、脚本零执行）。3s 内没看到
    # `runner: started` 一律视为不可用：先杀掉可能迟起的残余 PowerShell（它若迟到会
    # 在等尸后自己装，和直连安装器双装），再回退直接拉起安装器。
    if _wait_runner_started(runner_log, _RUNNER_START_TIMEOUT_SECONDS,
                            _RUNNER_START_POLL_SECONDS):
        log_line(runtime_dir, "auto-update: runner started (marker confirmed)")
        return
    with contextlib.suppress(Exception):  # 尽力而为：杀不掉让 OS 回收，不阻断回退
        if getattr(proc, "poll", lambda: 0)() is None:
            kill = getattr(proc, "kill", None)
            if kill:
                kill()
    _spawn_installer_direct(
        installer_argv, runner_log, runtime_dir,
        f"started timeout after {_RUNNER_START_TIMEOUT_SECONDS:.1f}s")


def _mac_app_bundle() -> Path | None:
    """当前 .app bundle 路径（PyInstaller onedir 形态 X.app/Contents/MacOS/X 上溯三级）。

    dev 态（裸 python 运行）解析不出 bundle 结构 → None＝调用方静默跳过。"""
    exe = Path(sys.executable).resolve()
    if exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents":
        return exe.parent.parent.parent
    return None


def _install_runner_script_macos() -> str:
    """macOS runner 脚本文本：等父进程死透（有界 60s）→ 挂载 DMG → ditto 复制 →
    codesign 完整性硬闸 → 同卷原子换装（失败回滚）→ 卸载 → 安装成功才 open 拉起。

    可变数据（pid/dmg/bundle/日志路径/拉起旗标）全部走 env（UPD_*）不拼进脚本文本
    ——与 Windows EncodedCommand 同一「零转义面」思路：路径里的空格/引号/中文不经过
    任何二次解析。等待段结果＋安装结果＋耗时照 Windows 口径留痕 runner 日志。
    换装序列：旧 bundle 先挪 .old-$$ 备份名再换入（同目录 rename 原子），换入失败
    立刻挪回；任何一步失败都不碰既有 bundle、绝不拉起窗口（本机保持旧版）。
    """
    return r'''
set -u
log() { printf '%s runner: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$UPD_RUNNER_LOG" 2>/dev/null || true; }
# 启动痕（与 Windows 同串 runner: started）：「执行体是否真的运行过」的第一判据
log "started (runner_pid=$$ parent=$UPD_PARENT)"
w0=$(date +%s)
n=0
while kill -0 "$UPD_PARENT" 2>/dev/null; do
  n=$((n+1))
  [ "$n" -ge 240 ] && break
  sleep 0.25
done
wait_s=$(( $(date +%s) - w0 ))
if kill -0 "$UPD_PARENT" 2>/dev/null; then parent_alive=1; else parent_alive=0; fi
t0=$(date +%s)
ok=0
detail=""
mp="$(mktemp -d "${TMPDIR:-/tmp}/ainovel-upd.XXXXXX" 2>/dev/null)" || mp=""
if [ -z "$mp" ]; then
  detail="mktemp failed"
elif ! hdiutil attach -nobrowse -readonly -noautoopen -mountpoint "$mp" "$UPD_DMG" >/dev/null 2>&1; then
  detail="hdiutil attach failed"
  rmdir "$mp" 2>/dev/null || true
else
  src="$(find "$mp" -maxdepth 1 -name '*.app' -print -quit)"
  if [ -z "$src" ]; then
    detail="no .app in dmg"
  else
    stage="${UPD_BUNDLE}.update"
    rm -rf "$stage"
    if ! ditto "$src" "$stage"; then
      detail="ditto copy failed"
      rm -rf "$stage"
    else
      # 隔离标记兜底（mac-gatekeeper-quarantine-diagnosis）：自更新下载源无
      # quarantine（httpx 下载不沾标）、ditto 也不继承——万一将来经过带标的
      # 通道，这里显式清掉，绝不把「换完启动被 Gatekeeper 拦」留给用户。
      xattr -cr "$stage" 2>/dev/null || true
      if ! codesign --verify --strict "$stage" 2>/dev/null; then
        detail="codesign verify failed"
        rm -rf "$stage"
      else
        old="${UPD_BUNDLE}.old-$$"
        swapped=0
        if mv "$UPD_BUNDLE" "$old" 2>/dev/null; then
          if mv "$stage" "$UPD_BUNDLE" 2>/dev/null; then
            swapped=1
          else
            mv "$old" "$UPD_BUNDLE" 2>/dev/null
          fi
        fi
        if [ "$swapped" -eq 1 ]; then
          rm -rf "$old"
          ok=1
          detail="install ok"
        else
          rm -rf "$stage"
          detail="swap failed (rolled back)"
        fi
      fi
    fi
  fi
  hdiutil detach "$mp" -force >/dev/null 2>&1 || true
  rmdir "$mp" 2>/dev/null || true
fi
install_s=$(( $(date +%s) - t0 ))
relaunched=0
if [ "$ok" -eq 1 ] && [ "${UPD_RELAUNCH:-0}" = "1" ]; then
  if open "$UPD_BUNDLE" 2>/dev/null; then relaunched=1; fi
fi
log "wait_s=$wait_s parent_alive_after_wait=$parent_alive install_ok=$ok detail=$detail install_seconds=$install_s relaunched=$relaunched"
# 终局痕（与 Windows 同串 runner: finished）：whatever 分支都先落一行再退出
status=failed
exit_code=1
if [ "$ok" -eq 1 ]; then status=ok; exit_code=0; fi
log "finished (status=$status exit=$exit_code detail=$detail)"
[ "$ok" -eq 1 ] && exit 0
exit 1
'''.strip()


def _spawn_install_runner_macos(parent_pid: int, dmg: Path, bundle: Path,
                                runner_log: Path, relaunch: bool) -> None:
    """detached bash runner：参数走 env 零转义面（见脚本注释）；start_new_session
    脱离本进程会话——父进程 os._exit 后 runner 独立存活接管安装时序。spawn 失败
    原样上抛（main 兜底留日志）：attempts 不递增，pending 留给下次退出链重试。"""
    import subprocess

    subprocess.Popen(
        ["/bin/bash", "-c", _install_runner_script_macos()],
        env={**_without_baked_env(os.environ),
             "UPD_PARENT": str(int(parent_pid)),
             "UPD_DMG": str(dmg),
             "UPD_BUNDLE": str(bundle),
             "UPD_RUNNER_LOG": str(runner_log),
             "UPD_RELAUNCH": "1" if relaunch else "0"},
        close_fds=True, start_new_session=True,
    )


def apply_pending_update(runtime_dir: Path) -> None:
    """消费 pending：复验→detached runner 等尸后同步执行静默安装（装完自动回新版）。

    判据逐条（评审 §4.3/§4.7）：TTL 内、文件在、sha 对上、平台在册；任一不过
    只留日志不动手（横幅自动回手动链）。平台分派（c-mac-autoupdate）：
    Windows＝Inno /VERYSILENT（/DIR 钉当前安装目录——数据跟目录走铁律；
    /AUTOLAUNCH=1 由安装器以原始用户令牌拉起新版，V-3 真机判例：必须带值）；
    macOS＝DMG 挂载＋bundle 原子换装（安装位钉死当前 .app 所在位置；安装目录
    不可写＝预检即跳过回手动链；relaunch 旗标由 runner 在安装成功后执行 open）。
    时序由 runner 背书（见文件尾段注释）：安装成功严格先于自动拉起。
    """
    data_root = get_install_dir() / "data"
    pending_path = data_root / "updates" / "pending.json"
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return  # 无 pending＝日常退出，零日志零动作
    except (OSError, ValueError):
        log_line(runtime_dir, "auto-update: pending.json unreadable, skipped")
        return
    if not isinstance(pending, dict) or not pending.get("file"):
        log_line(runtime_dir, "auto-update: pending.json malformed, skipped")
        return
    version = str(pending.get("version") or "?")
    attempts = int(pending.get("attempts") or 0)
    if attempts >= _PENDING_MAX_ATTEMPTS:
        log_line(runtime_dir, f"auto-update: attempts exhausted (v{version}), pending cleared")
        pending_path.unlink(missing_ok=True)
        return
    issued = float(pending.get("issued_at") or 0)
    # TTL 只辖「用户点击后的首次退出」；attempts≥1 的自愈重跑不受 TTL 拦（那是
    # 没干完的活，不是新意图），由重试上限防环。
    if attempts == 0 and time.time() - issued > _PENDING_TTL_SECONDS:
        log_line(runtime_dir, f"auto-update: relaunch expired (v{version}), skipped")
        return
    installer = Path(str(pending["file"]))
    if not installer.is_file():
        log_line(runtime_dir, f"auto-update: staged file missing ({installer}), skipped")
        return
    want = str(pending.get("sha256") or "").lower()
    if not want:
        # 缺指纹＝清单/标记不完整，按失败跳过（与 spec「任一不过 MUST 跳过」一致）
        log_line(runtime_dir, f"auto-update: pending missing sha256 (v{version}), skipped")
        return
    got = _sha256_of_file(installer)
    if got != want:
        log_line(runtime_dir, f"auto-update: sha mismatch on apply (v{version}), skipped")
        return
    updates_dir = installer.parent
    runner_log = updates_dir / "installer-runner.log"
    _mark_dispatch(runner_log, version, attempts + 1)
    if sys.platform == "win32":
        install_dir = Path(sys.executable).parent
        _spawn_install_runner(
            os.getpid(),
            [str(installer),
             "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
             f"/DIR={install_dir}",
             f"/LOG={updates_dir / 'installer.log'}",
             "/AUTOLAUNCH=1"],
            runner_log,
            runtime_dir,
            version=version,
            install_dir=install_dir,
            rollback_root=_rollback_root(),
            exe_name=Path(sys.executable).name,
            headless=os.environ.get("AINOVEL_RUNNER_HEADLESS") == "1",
        )
    elif sys.platform == "darwin":
        bundle = _mac_app_bundle()
        if bundle is None:
            # bundle 结构解析不出＝dev 态等非打包形态：无安装位可钉，留日志不动手
            log_line(runtime_dir,
                     f"auto-update: .app bundle not detected, pending v{version} ignored")
            return
        if not _install_dir_writable(bundle.parent):
            # 探针实测不可写（典型：非 admin 装于 /Applications）：预检即跳过，
            # 不 spawn 执行体不留半次换装——横幅回落手动链（官网下载覆盖装）
            log_line(runtime_dir,
                     f"auto-update: install dir not writable ({bundle.parent}), "
                     f"pending v{version} kept for manual chain")
            return
        _spawn_install_runner_macos(
            os.getpid(), installer, bundle, runner_log,
            bool(pending.get("relaunch", True)),
        )
    else:
        # 自动链未覆盖的平台：留 pending 不动手（回手动链）
        log_line(runtime_dir,
                 f"auto-update: platform {sys.platform} not supported by auto chain, "
                 f"pending v{version} ignored")
        return
    # pending 存活＋attempts 递增＝自愈起点：安装中断（断电/强杀）后下次启动
    # 由 _reconcile_pending 版本对拍收尾（成功→记账；未升级→下次退出链重跑，至多
    # _PENDING_MAX_ATTEMPTS 次后清标记升手动）。
    try:
        pending_path.write_text(
            json.dumps({**pending, "attempts": attempts + 1,
                        "issued_at": time.time()}, ensure_ascii=False),
            encoding="utf-8")
    except OSError:
        pass
    log_line(runtime_dir, f"auto-update: installer launched for v{version} "
                          f"(attempt {attempts + 1}, {installer.name}), exiting for silent install")


if __name__ == "__main__":
    main()

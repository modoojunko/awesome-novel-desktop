#!/usr/bin/env python3
"""c-wkwebview-sse-sink-probe 矩阵 runner（诊断工装，本机装机形态专用）。

配三件套用：假上游（fake_llm_probe.py）× 本地装机包真 WKWebView × 壳层
autodrive（pywebview_app.py SSE_MATRIX_*）——批次内逐轮把消息打进真 dock
输入框，真 chatApi→双端账本整链自跑；轮后拉两账对拍定位吞点（design D1/D2）。

两段用法：
  seed   一次性：起 app（无驱动）→ 等后端就绪 → 建《SSE 探针书》→ 建指到
         假上游的 api-config（vendor_override=deepseek，12-12 判例）→ 绑书
         → 权限档 confirm_each → 关 app；结果落 matrix_meta.json。
  batch  一批 = 某形态×某模式×N 轮：起假上游（--mode/--interval/--duration）
         → 带账本闸＋SSE_MATRIX_* 起 app → 睡满轮次窗口 → 关 → 拉
         app.log 的 assistant_sse_out 行＋sse_client_ledger.log 客户端账
         → 按 (runId, 事件序) 对拍 → findings JSON＋stdout 摘要表。

对拍口径：服务行 `n=… type=… run=…`；客户端行 kind=event 带 run+detail。
服务有客户端无（且 flush 导出在案）＝传输链吞；客户端整批缺失＝反向导出
通道死（H4 线索）；两端全等＝本轮干净。
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

APPDATA = Path.home() / "Library" / "Application Support" / "AwesomeNovel"
APP_BIN = Path("/Applications/AwesomeNovel.app/Contents/MacOS/AwesomeNovel")
# 8790 已被本机 node 常驻进程占用（11-51 实锤 bind 即死＋stderr 吞掉不可见）
FAKE_PORT = 18790
META_PATH = Path("/tmp/sse-matrix/matrix_meta.json")
OUT_DIR = Path("/tmp/sse-matrix")
# 两本账落位分叉：服务侧 app.log 走壳层注入 AINOVEL_LOG_DIR（运行目录/logs）；
# 客户端 sse_client_ledger.log 走诊断端点的 DATA_ROOT/logs（打包态=data/logs）
SERVER_LOG = APPDATA / "logs" / "app.log"
CLIENT_LOG = APPDATA / "data" / "logs" / "sse_client_ledger.log"
CONFIG_FILE = APPDATA / "data" / "config.json"  # 打包态 DATA_ROOT=data/
MODEL = "fake-probe-model"

# 各模式的假上游参数＋单轮窗口（轮间等待须盖过停车/流时长＋收口余量）
MODE_PROFILES = {
    # 补话轮 duration 60s（闸停 300s＋补话 60s＋开销）＝轮窗 400s 盖整轮收口，
    # 防下一轮把上一轮补话流截断成对拍噪声
    "tool_gate": {"fake_args": ["--interval", "15", "--duration", "60"], "wait": 400},
    "heartbeat": {
        "fake_args": ["--interval", "15", "--duration", "1740"],
        "wait": 1800,
    },
    "payload": {"fake_args": ["--payload-kb", "80"], "wait": 90},
    "burst": {"fake_args": ["--rate", "20", "--duration", "60"], "wait": 150},
}


def _log(msg: str) -> None:
    print(f"[matrix {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _token() -> str:
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    tok = cfg.get("token") or ""
    assert tok, f"config.json 无 token——app 未登录（{CONFIG_FILE}）"
    return tok


def _wait_backend(timeout: float = 120.0) -> int:
    # token 是前置条件不是瞬态——读一次放循环外，缺文件/缺 token 须立刻炸响，
    # 不能落进 OSError 宽 catch 变成 120s 静默空转（11-51 seed 实锤）
    tok = _token()
    port_file = APPDATA / "port.json"
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            port = json.loads(port_file.read_text())["port"]
        except (OSError, ValueError, KeyError):
            time.sleep(1)
            continue
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/novels",
                headers={"Authorization": f"Bearer {tok}"},
            )
            urllib.request.urlopen(req, timeout=3)
            return port
        except urllib.error.HTTPError:
            return port  # 401/403 也证明后端活着
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(1)
    raise SystemExit("后端等待超时（port.json 未出现或健康探测不通）")


def _api(port: int, method: str, path: str, payload: dict | None = None) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        headers={
            "Authorization": f"Bearer {_token()}",
            "Content-Type": "application/json",
        },
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit(
            f"{method} {path} → HTTP {e.code}: {e.read().decode('utf-8')[:400]}"
        ) from e


def _launch_app(extra_env: dict[str, str]) -> subprocess.Popen:
    env = {
        **os.environ,
        "SSE_OUT_LEDGER": "1",
        "SSE_DIAG_LEDGER": "1",
        **extra_env,
    }
    return subprocess.Popen(
        [str(APP_BIN)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def _stop(proc: subprocess.Popen | None) -> None:
    if proc and proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _start_fake(mode: str, mode_args: list[str]) -> subprocess.Popen:
    here = Path(__file__).resolve().parent
    # stderr 透传不吞：bind 崩（端口被占）等情况必须可见（8790 被占即死无痕的教训）
    return subprocess.Popen(
        [
            sys.executable,
            str(here / "fake_llm_probe.py"),
            "--port",
            str(FAKE_PORT),
            "--mode",
            mode,
            *mode_args,
        ],
    )


# ── seed ─────────────────────────────────────────────────────────────────────


def cmd_seed(args: argparse.Namespace) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if META_PATH.exists():
        _log(f"meta 已在：{META_PATH}（如需重做请删）")
        return
    fake = _start_fake("heartbeat", ["--interval", "5", "--duration", "600"])
    time.sleep(1.0)
    app = _launch_app({})
    try:
        port = _wait_backend()
        _log(f"backend ready port={port}，开建探针书")
        book = _api(
            port, "POST", "/api/novels", {"name": "SSE探针书", "source": "manual"}
        )
        cfg = _api(
            port,
            "POST",
            "/api/v1/api-configs",
            {
                "name": "SSE探针假上游",
                "vendor_id": "deepseek",
                "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                "api_key": "sk-probe",
                "vendor_override": "deepseek",
                "models": [MODEL],
            },
        )
        _api(
            port,
            "PUT",
            f"/api/v1/novels/{book['id']}/ai-model",
            {"api_config_id": cfg["id"], "model": MODEL},
        )
        _api(
            port,
            "POST",
            f"/api/novels/{book['id']}/assistant/permission-tier",
            {"tier": "confirm_each"},
        )
        META_PATH.write_text(
            json.dumps(
                {"book_id": book["id"], "api_config_id": cfg["id"], "model": MODEL}
            ),
            encoding="utf-8",
        )
        _log(f"seed 完成：book={book['id']} config={cfg['id']}")
    finally:
        _stop(app)
        _stop(fake)


# ── batch ───────────────────────────────────────────────────────────────────


def _pull_server_ledger(since: float) -> list[dict]:
    """app.log 里 assistant_sse_out 行 → 结构化（带 log 行时刻）。"""
    out: list[dict] = []
    if not SERVER_LOG.exists():
        return out
    for line in SERVER_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
        if "assistant_sse_out" not in line:
            continue
        ts = line.split(" - ", 1)[0].split(",")[0]
        rec = {"ts": ts, "raw": line}
        for kv in line.split():
            if kv.startswith(("n=", "type=", "run=", "step=", "bytes=")):
                k, _, v = kv.partition("=")
                rec[k] = v
        out.append(rec)
    # 本批窗口过滤交给调用方（按行序切片成本高，先全量返回）
    return [r for r in out if r.get("type")]


def _pull_client_ledger() -> list[dict]:
    """sse_client_ledger.log 反向导出通道落盘行。"""
    if not CLIENT_LOG.exists():
        return []
    out: list[dict] = []
    for line in CLIENT_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _diff(server: list[dict], client: list[dict]) -> dict:
    """按 (runId, 事件序) **逐条**对拍（内容+序，非仅数量）。

    只比数量会把「中途缺行」（客户端漏中间某条但后续全到，长度相等）误判成
    干净——而中途吞流正是本调查要抓的形态之一。判据三件套：
    first_mismatch（同下标内容不符＝错位/中途缺行）＋missing_tail（客户端
    截尾缺行）＋长度全等。服务 n 序全局连续，客户端只到 flush 截点。
    """
    runs: dict[str, dict] = {}
    for s in server:
        r = runs.setdefault(s.get("run", "-"), {"server": [], "client": []})
        r["server"].append(s)
    for c in client:
        if c.get("kind") == "event" and c.get("run") in runs:
            runs[c["run"]]["client"].append(c)
    detail: dict[str, dict] = {}
    for run, r in runs.items():
        s_seq = [x.get("type") for x in r["server"]]
        c_seq = [x.get("detail") for x in r["client"]]
        first_mismatch = next(
            (i for i, (a, b) in enumerate(zip(s_seq, c_seq, strict=False)) if a != b),
            None,
        )
        missing_tail = s_seq[len(c_seq) :] if len(c_seq) < len(s_seq) else []
        detail[run] = {
            "server_n": len(s_seq),
            "client_n": len(c_seq),
            "first_mismatch": first_mismatch,
            "missing_tail": missing_tail,
            "clean": (
                first_mismatch is None and not missing_tail and len(c_seq) == len(s_seq)
            ),
        }
    n_server_total = sum(d["server_n"] for d in detail.values())
    n_client_total = sum(d["client_n"] for d in detail.values())
    return {
        "runs": detail,
        "server_total": n_server_total,
        "client_total": n_client_total,
    }


def cmd_batch(args: argparse.Namespace) -> None:
    assert META_PATH.exists(), "先跑 seed"
    meta = json.loads(META_PATH.read_text(encoding="utf-8"))
    profile = MODE_PROFILES[args.mode]
    wait_s = args.wait or profile["wait"]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    n_server_before = len(_pull_server_ledger(0))
    n_client_before = len(_pull_client_ledger())
    fake = _start_fake(args.mode, profile["fake_args"])
    time.sleep(1.0)
    app = _launch_app(
        {
            "SSE_MATRIX_AUTODRIVE": "1",
            "SSE_MATRIX_ROUNDS": str(args.rounds),
            "SSE_MATRIX_WAIT": str(int(wait_s)),
            "SSE_MATRIX_BOOK": meta["book_id"],
            "SSE_MATRIX_MSG": args.msg,
        }
    )
    _log(
        f"batch 起：shape={args.shape} mode={args.mode} rounds={args.rounds} wait={wait_s}s"
    )
    batch_start = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        # 轮次窗口＝rounds×wait＋首条前余量；末批再给 flush 留 15s。
        # 窗口内 15s 一查失败标记（heal TIMEOUT/tab NOT FOUND/drive failed）——
        # autodrive 判死即早收，不陪跑满窗（首跑 no-tab 陪跑 20min 教训）。
        # 只认本批起点之后落的新行，历史批的失败行不算。
        deadline = time.monotonic() + 15 + args.rounds * wait_s + 15
        startup_log = APPDATA / "logs" / "startup.log"
        fail_markers = ("heal TIMEOUT", "NOT FOUND", "drive failed", "autodrive FAILED")
        while time.monotonic() < deadline:
            time.sleep(15)
            try:
                tail = startup_log.read_text(encoding="utf-8", errors="replace")[-4000:]
            except OSError:
                continue
            recent = [
                ln
                for ln in tail.splitlines()
                if "autodrive" in ln
                and any(m in ln for m in fail_markers)
                and ln[1:20] >= batch_start
            ]
            if recent:
                _log("autodrive 判死早收：" + recent[-1][21:])
                break
    finally:
        _stop(app)
        _stop(fake)
    _log("拉双端账本对拍")
    server = _pull_server_ledger(0)[n_server_before:]
    client = _pull_client_ledger()[n_client_before:]
    report = _diff(server, client)
    findings = {
        "shape": args.shape,
        "mode": args.mode,
        "rounds": args.rounds,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "server_lines": server,
        "client_lines": client,
        "diff": report,
    }
    out = OUT_DIR / f"{args.shape}_{args.mode}_{time.strftime('%H%M%S')}.json"
    out.write_text(json.dumps(findings, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"对拍：server={report['server_total']} client={report['client_total']}")
    for run, d in report["runs"].items():
        if d["clean"]:
            flag = "干净"
        elif d.get("first_mismatch") is not None:
            flag = f"序列错位/中途缺行 @第{d['first_mismatch']}条"
        else:
            flag = f"吞尾 {len(d['missing_tail'])} 条"
        _log(f"  run={run}: server={d['server_n']} client={d['client_n']} → {flag}")
        if d["missing_tail"]:
            _log(f"    缺尾序列: {d['missing_tail'][:8]}")
    _log(f"findings → {out}")
    if not report["runs"]:
        _log("⚠ 零轮信号——autodrive 可能没发出去（查 startup.log autodrive 行）")


def main() -> int:
    p = argparse.ArgumentParser(description="c-wkwebview-sse-sink-probe 矩阵 runner")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed")
    b = sub.add_parser("batch")
    b.add_argument("--shape", required=True, help="形态标签：clean/proxy/payload/burst")
    b.add_argument(
        "--mode", required=True, choices=list(MODE_PROFILES), help="假上游模式"
    )
    b.add_argument("--rounds", type=int, default=1)
    b.add_argument("--wait", type=float, default=0, help="轮间等待秒（缺省按模式档）")
    b.add_argument("--msg", default="帮我新增一章《探针验证章》。")
    args = p.parse_args()
    if args.cmd == "seed":
        cmd_seed(args)
    else:
        cmd_batch(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

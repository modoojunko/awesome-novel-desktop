#!/usr/bin/env python3
"""c-wkwebview-sse-sink-probe 慢桩假上游（诊断驱动器，非产品代码）。

12-12 吞流案复现配方（[[c-gate-card-invisible-live-replay]]）的脚本化升级
（design.md D2）：OpenAI 兼容假服务，四种节奏模式驱动复现矩阵——

  heartbeat  每 --interval 秒一条 delta（默认 15s，长轮 30-60min）。兼作 D4
             心跳可行性探针：慢而不断的流能否活着穿过 WKWebView 传输链。
  payload    3 小 delta 后发一条 --payload-kb KB 巨型 delta（>64KB 单事件，
             WebKit 缓冲/背压探针 H2）。
  burst      --rate 条/秒小 delta（默认 20/s，高频背压探针 H2/H4）。
  tool_gate  复刻 12-12 案形：首轮（带 tools）回 add_chapter tool_calls 触发
             「每写必确认」闸停车；次轮（messages 含 role=tool）按 heartbeat
             节奏流正文——排停车等待期的吞流。

配方硬约束（12-12 判例）：api-config 建行 base_url 指本服务、vendor 必须
override 成 deepseek（ai_providers/profiles.py `_NATIVE_TOOLS_VENDORS` 才走
原生 FC），再 PUT /api/v1/novels/{id}/ai-model 绑书。保存时的连通探针
（api_configs/connection.py）走 GET /models＋非流式「你好」——本服务同接。

零依赖（纯 stdlib asyncio 裸 HTTP），SSE 逐事件一个 HTTP chunk——tasks 2.4
的 loopback tcpdump 可按 chunk 边界读字节面。每事件同步打 stderr 计数行，
与 curl 直连核对节奏（tasks 2.1 验证口径）。

用法：
  python scripts/fake_llm_probe.py --mode heartbeat --port 8788 --duration 1800
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

_MODEL = "fake-probe-model"


def _log(msg: str) -> None:
    print(
        f"[fake_llm_probe] {time.strftime('%H:%M:%S')} {msg}",
        file=sys.stderr,
        flush=True,
    )


# ── SSE 载荷形状（openai SDK chat.completions.create 流式契约）──


def _delta_obj(
    content: str | None = None,
    tool_calls: list | None = None,
    finish: str | None = None,
    model: str = "",
) -> dict:
    d: dict = {}
    if content is not None:
        d["content"] = content
    if tool_calls is not None:
        d["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-fake-probe",
        "object": "chat.completion.chunk",
        "model": model or _MODEL,
        "choices": [{"index": 0, "delta": d, "finish_reason": finish}],
    }


def _usage_obj(model: str = "") -> dict:
    """流末 usage-only 块（choices=[]）——chat.py 显式兼容该形态。"""
    return {
        "id": "chatcmpl-fake-probe",
        "object": "chat.completion.chunk",
        "model": model or _MODEL,
        "choices": [],
        "usage": {"prompt_tokens": 100, "completion_tokens": 200, "total_tokens": 300},
    }


_ADD_CHAPTER_CALL = {
    "index": 0,
    "id": "call-probe-add-chapter",
    "type": "function",
    "function": {
        "name": "add_chapter",
        "arguments": json.dumps(
            {"volume_ref": "vol-1", "title": "探针验证章", "fields": {}},
            ensure_ascii=False,
        ),
    },
}


# ── 节奏模式：yield 事件 dict，writer 负责序列化与 chunked 出门 ──


async def _gen_heartbeat(args, model: str):
    """每 interval 秒一条 delta，首条立即（first_content_timeout 守卫安全）。"""
    t0 = time.monotonic()
    i = 0
    yield _delta_obj(content="[probe 心跳 0] 流开线。", model=model)
    while time.monotonic() - t0 < args.duration:
        await asyncio.sleep(args.interval)
        i += 1
        yield _delta_obj(content=f"[probe 心跳 {i}] 流仍在走，第 {i} 跳。", model=model)
    yield _delta_obj(finish="stop", model=model)


async def _gen_payload(args, model: str):
    """3 小 delta → 单条 >--payload-kb KB 巨型 delta → 收口（H2 缓冲/背压探针）。"""
    yield _delta_obj(content="[probe payload] 预热 1/3。", model=model)
    await asyncio.sleep(1)
    yield _delta_obj(content="[probe payload] 预热 2/3。", model=model)
    await asyncio.sleep(1)
    yield _delta_obj(
        content="[probe payload] 预热 3/3，下一条是大 payload。", model=model
    )
    await asyncio.sleep(1)
    # ASCII 单字节——payload_kb 与字节长严格相等，curl 对拍无歧义
    yield _delta_obj(content="A" * (args.payload_kb * 1024), model=model)
    _log(f"巨型 delta 已发：{args.payload_kb}KB")
    await asyncio.sleep(1)
    yield _delta_obj(content="[probe payload] 尾随小 delta。", model=model)
    yield _delta_obj(finish="stop", model=model)


async def _gen_burst(args, model: str):
    """rate 条/秒小 delta，首条立即（H2/H4 高频背压探针）。"""
    yield _delta_obj(content="[probe burst] 流开线。", model=model)
    t0 = time.monotonic()
    i = 0
    gap = 1.0 / args.rate
    while time.monotonic() - t0 < args.duration:
        await asyncio.sleep(gap)
        i += 1
        yield _delta_obj(content=f"[probe burst {i}]", model=model)
    yield _delta_obj(finish="stop", model=model)


async def _gen_tool_gate(args, model: str, second_hop: bool):
    """12-12 案形复刻：首轮回 add_chapter tool_calls 触发「每写必确认」闸停车；
    后续轮（messages 已带 tool 回执或带 tool_calls 的 assistant 消息——含闸
    300s 超时后的补话轮）一律按 heartbeat 节奏流正文，防二次闸成环。"""
    if not second_hop:
        yield _delta_obj(tool_calls=[_ADD_CHAPTER_CALL], model=model)
        yield _delta_obj(finish="tool_calls", model=model)
        return
    async for ev in _gen_heartbeat(args, model):
        yield ev


# ── 裸 HTTP（chunked SSE 出门；非流式探针走 Content-Length JSON）──


class _Conn:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer

    def _write_head(self, status: str, headers: list[str]) -> None:
        self.writer.write(f"HTTP/1.1 {status}\r\n".encode())
        self.writer.write(b"".join(f"{h}\r\n".encode() for h in headers))

    async def send_json(self, status: str, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._write_head(
            status,
            [
                "Content-Type: application/json",
                "Content-Length: " + str(len(body)),
                "Connection: keep-alive",
            ],
        )
        self.writer.write(b"\r\n" + body)
        await self.writer.drain()

    async def send_sse(self, agen) -> None:
        self._write_head(
            "200 OK",
            [
                "Content-Type: text/event-stream; charset=utf-8",
                "Cache-Control: no-cache",
                "Transfer-Encoding: chunked",
                "Connection: keep-alive",
            ],
        )
        self.writer.write(b"\r\n")
        n = 0
        async for ev in agen:
            line = f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode()
            self.writer.write(f"{len(line):X}\r\n".encode() + line + b"\r\n")
            await self.writer.drain()
            n += 1
            _log(
                f"事件 {n} 出门 finish={ev['choices'][0]['finish_reason'] if ev['choices'] else 'usage'} bytes={len(line)}"
            )
        done = b"data: [DONE]\n\n"
        self.writer.write(f"{len(done):X}\r\n".encode() + done + b"\r\n" + b"0\r\n\r\n")
        await self.writer.drain()
        _log(f"SSE 收口：{n} 事件 + [DONE]")


async def _handle(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, args
) -> None:
    conn = _Conn(reader, writer)
    peer = writer.get_extra_info("peername")
    try:
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
            headers = {}
            for h in lines[1:]:
                if ":" in h:
                    k, v = h.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            length = int(headers.get("content-length", "0"))
            body_raw = await reader.readexactly(length) if length else b""
            body = {}
            if body_raw:
                try:
                    body = json.loads(body_raw)
                except ValueError:
                    body = {}
            model = str(body.get("model") or _MODEL)
            if path.endswith("/models"):
                _log(f"{peer} GET models")
                await conn.send_json(
                    "200 OK", {"object": "list", "data": [{"id": _MODEL}]}
                )
                continue
            if path.endswith("/chat/completions") and method == "POST":
                if not body.get("stream"):
                    # 保存门禁「你好」最小生成探针（api_configs/connection.py）
                    _log(f"{peer} 非流式探针 → pong")
                    await conn.send_json(
                        "200 OK",
                        {
                            "id": "chatcmpl-fake-probe",
                            "object": "chat.completion",
                            "model": model,
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": "pong"},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 8,
                                "completion_tokens": 1,
                                "total_tokens": 9,
                            },
                        },
                    )
                    continue
                messages = body.get("messages") or []
                # 后续轮判定：tool 回执在册，或 assistant 已带 tool_calls
                # （闸 300s 超时后的补话轮形态）——都按次轮流正文
                second_hop = any(
                    (m.get("role") == "tool")
                    or (m.get("role") == "assistant" and m.get("tool_calls"))
                    for m in messages
                    if isinstance(m, dict)
                )
                _log(f"{peer} 流式请求 mode={args.mode} second_hop={second_hop}")
                if args.mode == "tool_gate":
                    agen = _gen_tool_gate(args, model, second_hop)
                elif args.mode == "payload":
                    agen = _gen_payload(args, model)
                elif args.mode == "burst":
                    agen = _gen_burst(args, model)
                else:
                    agen = _gen_heartbeat(args, model)
                await conn.send_sse(agen)
                continue
            await conn.send_json(
                "404 Not Found",
                {"error": {"message": f"fake probe: 不接 {method} {path}"}},
            )
    except (
        asyncio.IncompleteReadError,
        ConnectionResetError,
        asyncio.LimitOverrunError,
    ):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionResetError, BrokenPipeError):
            pass


async def main() -> None:
    p = argparse.ArgumentParser(description="c-wkwebview-sse-sink-probe 慢桩假上游")
    p.add_argument("--port", type=int, default=8788)
    p.add_argument(
        "--mode",
        choices=["heartbeat", "payload", "burst", "tool_gate"],
        default="heartbeat",
    )
    p.add_argument(
        "--interval",
        type=float,
        default=15.0,
        help="heartbeat/tool_gate 次轮的 delta 间隔秒",
    )
    p.add_argument("--rate", type=float, default=20.0, help="burst 模式每秒条数")
    p.add_argument("--duration", type=float, default=1800.0, help="长轮时长秒")
    p.add_argument(
        "--payload-kb",
        type=int,
        default=80,
        help="payload 模式巨型 delta 字节（KB，须>64）",
    )
    args = p.parse_args()
    if args.mode == "payload" and args.payload_kb <= 64:
        p.error("--payload-kb 须 >64（探针口径：>64KB 单事件）")
    server = await asyncio.start_server(
        lambda r, w: _handle(r, w, args), "127.0.0.1", args.port
    )
    _log(
        f"假上游上线 127.0.0.1:{args.port} mode={args.mode} interval={args.interval} rate={args.rate} duration={args.duration}s payload_kb={args.payload_kb}"
    )
    _log(
        "配方：api-config base_url=http://127.0.0.1:"
        + str(args.port)
        + "/v1 + vendor override=deepseek + 绑书 ai-model"
    )
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())

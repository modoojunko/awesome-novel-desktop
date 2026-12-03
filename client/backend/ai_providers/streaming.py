"""Inline <think> stripping state machine shared by providers.

MiniMax M2/M3 系（OpenAI 协议原生格式）把思考以 `<think>…</think>` 内联在 content
交付（官方文档明示需手动解析）；c-thinking-display 起思考段经 thinking 通道透出，
不进入交付正文。
"""

from __future__ import annotations

_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


class _InlineThinkStripper:
    """跨 chunk 的内联思考剥离状态机。

    HOLDING：以「缓冲是否为 `<think>` 的前缀」判定——凑齐完整开标签转
    STRIPPING；仍可能是前缀（如 "<th"）继续攒；一旦偏离（首个字符 ≠ "<"
    即命中）缓冲整体放行转 PASSING，普通模型首 chunk 零延迟直通；
    STRIPPING：思考段滑窗外增量透出进 `thinking` 列表（调用方逐 chunk
    排空），仅保留尾部 ≤len(闭标签)-1 字符滑窗防 `</think>` 裂在 chunk
    边界，内存有界；PASSING：直通，但以 ≤len(开标签)-1 字符尾部扣留扫描
    中段再开标签（M2 系交错思考：正文后再开 `<think>` 转回 STRIPPING，
    第二段思考不漏进交付文本——尾部扣留仅发生在疑似标签前缀时，普通
    正文仍零延迟直通）。
    流结束仍 HOLDING＝余量按非思考形态交付（未凑齐完整开标签即永不命中
    剥离形态，如 "<th" 截断流）；仍 STRIPPING＝整段按思考处理不交付
    （未闭合兜底，空产物由既有重试/报错路径接管）；PASSING 尾部扣留
    余量按正文交付。内部异常按原始文本兜底——净化尽力而为，不得毁掉
    正常生成。流式逐 chunk feed、非流式 strip_inline_think 一次喂入，
    共用同一核心防双实现漂移。
    """

    def __init__(self) -> None:
        self._mode = "holding"
        self._buf = ""
        self._tail = ""  # PASSING 态的疑似标签前缀扣留（≤len(开标签)-1）
        self._broken = False
        # 思考增量透出（c-thinking-display）：滑窗外增量逐段追加，调用方
        # 每 chunk 后排空；与正文放行共用边界处理，防双实现漂移
        self.thinking: list[str] = []

    def _flush_close(self) -> str:
        """在当前缓冲上找闭标签：未闭合→滑窗外增量透出、保留尾部滑窗（防
        标签裂边界）；闭合→闭标签前思考段透出、余量转 PASSING 放行。"""
        end = self._buf.find(_THINK_CLOSE)
        if end < 0:
            keep = len(_THINK_CLOSE) - 1
            if len(self._buf) > keep:
                self.thinking.append(self._buf[:-keep])
                self._buf = self._buf[-keep:]
            return ""
        self._mode = "passing"
        if end:
            self.thinking.append(self._buf[:end])
        out = self._buf[end + len(_THINK_CLOSE):]
        self._buf = ""
        return out

    def _pass_scan(self, chunk: str) -> str:
        """PASSING 态直通＋中段开标签扫描：疑似 `<think>` 前缀的尾部扣留，
        凑齐完整开标签转 STRIPPING（余量进剥离段）。"""
        self._tail += chunk
        out = ""
        while True:
            i = self._tail.find(_THINK_OPEN)
            if i < 0:
                keep = 0
                for k in range(min(len(_THINK_OPEN) - 1, len(self._tail)), 0, -1):
                    if _THINK_OPEN.startswith(self._tail[-k:]):
                        keep = k
                        break
                cut = len(self._tail) - keep
                out += self._tail[:cut]
                self._tail = self._tail[cut:]
                return out
            out += self._tail[:i]
            self._buf = self._tail[i + len(_THINK_OPEN):]
            self._tail = ""
            self._mode = "stripping"
            return out + self._flush_close()

    def feed(self, chunk: str) -> str:
        """喂入一个增量，返回本次可放行的正文（思考段走 `thinking` 列表）。"""
        if self._broken:
            return chunk
        if not chunk:
            return ""
        try:
            if self._mode == "passing":
                return self._pass_scan(chunk)
            if self._mode == "holding":
                self._buf += chunk
                if self._buf.startswith(_THINK_OPEN):
                    # 判明内联思考：本 chunk 余量（摘除开标签）就地进剥离段
                    self._mode = "stripping"
                    self._buf = self._buf[len(_THINK_OPEN):]
                    return self._flush_close()
                if (
                    len(self._buf) < len(_THINK_OPEN)
                    and _THINK_OPEN.startswith(self._buf)
                ):
                    return ""  # 仍可能是开标签前缀（如 "<th"），继续攒
                # 判明非思考形态：全部放行——首个字符 ≠ "<" 时零延迟直通
                self._mode = "passing"
                self._tail = ""
                out, self._buf = self._buf, ""
                return self._pass_scan(out)
            # stripping：先累积本 chunk 再找闭标签
            self._buf += chunk
            return self._flush_close()
        except Exception:  # noqa: BLE001 — 异常按原始交付兜底（spec 行为钉）
            self._broken = True
            self._buf = ""
            self._tail = ""
            return chunk

    def finish(self) -> str:
        """流结束收尾：返回剩余应交付的正文（见类注的未闭合/短文本兜底）。"""
        if self._broken:
            return ""
        if self._mode == "holding":
            out, self._buf = self._buf, ""
            self._mode = "passing"
            return out
        out, self._tail = self._tail, ""  # PASSING 尾部扣留余量按正文交付
        self._mode = "passing"
        self._buf = ""
        return out


def strip_inline_think(text: str) -> str:
    """非流式出口的内联思考剥离：一次喂入＋收尾，与流式共用状态机。"""
    if not text or not text.startswith(_THINK_OPEN):
        return text
    s = _InlineThinkStripper()
    return s.feed(text) + s.finish()

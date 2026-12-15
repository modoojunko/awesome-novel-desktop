"""通用文件型 staged apply 原语（c-agent-runtime-sqlite 2.5）。

给未来「文件型 caps（章纲/设定 YAML 等）写 effect adapter」提供可复用的落盘
底座：**同目录临时文件 + fsync + os.replace 原子替换**、可选 ``expected_sha256``
乐观并发门槛、以及「目标内容已经相同 → changed=False」的幂等重试语义。它只
负责把一个已确定的内容安全地原子写入路径，不自行执行业务校验/事务编排。

当前盘点：本仓设定（genre/story/world）与大多数书数据已迁入 SQLite
（``filesystem.db_storage.DatabaseFileBackend`` 读写 ``project_settings``），
因此不是真文件写，也尚未接写 effect adapter；本原语作为后续 true-file caps
（若仍有 YAML/outline 文件写路径）的接入件，**不伪造已接入**。
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


class StagedApplyError(Exception):
    """staged apply 基础异常（稳定 code/details 供上层映射）。"""

    code = "staged_apply_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict | None = None,
    ) -> None:
        if code is not None:
            self.code = code
        self.details = dict(details or {})
        super().__init__(message)

    def to_dict(self) -> dict:
        return {
            "ok": False,
            "code": self.code,
            "message": str(self),
            "details": dict(self.details),
        }


class StagedApplyConflictError(StagedApplyError):
    """磁盘当前 sha256 与调用方期望不一致（有人先改过）——拒绝覆盖。"""

    code = "staged_apply_conflict"


class StagedApplyPathError(StagedApplyError):
    """相对路径越出 root（绝对路径 / ``..``）。"""

    code = "staged_apply_path_invalid"


@dataclass(frozen=True)
class StagedApplyResult:
    path: str
    changed: bool
    before_sha256: str | None
    after_sha256: str
    bytes_written: int

    def to_dict(self) -> dict:
        return asdict(self)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve_under_root(root_path: str | os.PathLike[str], relative_path: str) -> Path:
    root = Path(root_path).resolve()
    rel = str(relative_path or "")
    candidate_rel = Path(rel)
    if not rel or candidate_rel.is_absolute():
        raise StagedApplyPathError(
            "staged apply 只接受 root 内的相对路径",
            details={"relative_path": rel},
        )
    target = (root / candidate_rel).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise StagedApplyPathError(
            "staged apply 路径越出 root，拒绝写入",
            details={"relative_path": rel},
        ) from exc
    if target == root:
        raise StagedApplyPathError("staged apply 目标是 root 目录，拒绝写入")
    return target


def current_sha256(root_path: str | os.PathLike[str], relative_path: str) -> str | None:
    """读 target 当前内容的 sha256；不存在返回 None（不创建文件）。"""
    target = _resolve_under_root(root_path, relative_path)
    if not target.exists():
        return None
    if not target.is_file():
        raise StagedApplyPathError("staged apply 目标不是普通文件")
    return _sha256(target.read_bytes())


def _fsync_dir(directory: Path) -> None:
    """目录 fsync，尽量保证 replace 的目录项也落盘（平台不支持时忽略）。"""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        try:
            os.fsync(fd)
        except OSError:
            pass
    finally:
        os.close(fd)


def staged_write_bytes(
    root_path: str | os.PathLike[str],
    relative_path: str,
    data: bytes,
    *,
    expected_sha256: str | None = None,
) -> StagedApplyResult:
    """原子写 ``data`` 到 root 内相对路径；带期望 sha256 的乐观并发门槛。

    - ``expected_sha256`` 给定且当前文件 sha（文件不存在为 None）不一致 →
      :class:`StagedApplyConflictError`，不覆盖新内容；
    - 当前字节与 ``data`` 相同 → 直接返回 ``changed=False``（幂等重试不再写盘）；
    - 写入用同目录临时文件 + fsync + ``os.replace``，失败清理临时文件。

    同步函数（适合 ``asyncio.to_thread``/同步服务调用）；不 commit 业务
    ``agent_write_effects``——调用方须把 effect 记录放在成功落盘后的同一事务/
    outbox 协议里（文件不是数据库事务参与者）。
    """
    target = _resolve_under_root(root_path, relative_path)
    before: bytes | None = target.read_bytes() if target.exists() else None
    if before is not None and not target.is_file():
        raise StagedApplyPathError("staged apply 目标不是普通文件")
    before_sha = _sha256(before) if before is not None else None
    if expected_sha256 is not None and expected_sha256 != before_sha:
        raise StagedApplyConflictError(
            "文件在你之后又被修改过，staged apply 拒绝覆盖。",
            details={
                "relative_path": relative_path,
                "expected_sha256": expected_sha256,
                "current_sha256": before_sha,
            },
        )
    after_sha = _sha256(data)
    if before == data:
        return StagedApplyResult(
            path=str(target),
            changed=False,
            before_sha256=before_sha,
            after_sha256=after_sha,
            bytes_written=0,
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".staged", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        _fsync_dir(target.parent)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return StagedApplyResult(
        path=str(target),
        changed=True,
        before_sha256=before_sha,
        after_sha256=after_sha,
        bytes_written=len(data),
    )


def staged_write_text(
    root_path: str | os.PathLike[str],
    relative_path: str,
    text: str,
    *,
    expected_sha256: str | None = None,
    encoding: str = "utf-8",
) -> StagedApplyResult:
    """``staged_write_bytes`` 的文本便捷入口。"""
    return staged_write_bytes(
        root_path,
        relative_path,
        text.encode(encoding),
        expected_sha256=expected_sha256,
    )


__all__ = [
    "StagedApplyConflictError",
    "StagedApplyError",
    "StagedApplyPathError",
    "StagedApplyResult",
    "current_sha256",
    "staged_write_bytes",
    "staged_write_text",
]

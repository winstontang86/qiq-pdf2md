"""
pdf2md.observability — 结构化事件流（ADR-005）

唯一真相来源：所有阶段/Provider 通过 emit() 发事件；事件既写 JSON 日志，又按关键性附加到
SkillResult.events。stage_timer 负责 stage_start/stage_end 成对埋点并累加 stage_timings。

禁止业务代码直接 `print` 或使用 logging。升级到 OTel 只需改本文件内实现。
"""
from __future__ import annotations

import json
import logging
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from pdf2md.core.models import TaskContext

# ---------------------------------------------------------------------------
# 事件模型
# ---------------------------------------------------------------------------

StageName = Literal[
    "entry",
    "capabilities",
    "analyze",
    "extract",
    "compose",
    "inspect",
    "retry",
    "budget",
    "fallback",
]


@dataclass
class ObservabilityEvent:
    ts: str
    trace_id: str
    stage: StageName
    event: str
    level: str = "info"
    page_index: int | None = None
    elapsed_ms: int | None = None
    data: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 关键事件白名单（ADR-005 §13.3）
# 仅这些事件默认进入 SkillResult.events；其他事件仅写日志。
# ---------------------------------------------------------------------------

_CRITICAL_EVENTS: set[str] = {
    "pipeline_start",
    "pipeline_end",
    "capability_probed",
    "stage_start",
    "stage_end",
    "page_start",
    "page_end",
    "page_timeout",
    "budget_warning",
    "budget_exhausted",
    "provider_unavailable",
    "provider_error",
    "degraded",
    "quality_issue",
    "retry_attempt",
}

_LEVEL_ORDER = {"debug": 10, "info": 20, "warn": 30, "error": 40}

# ---------------------------------------------------------------------------
# 日志器
# ---------------------------------------------------------------------------

_logger = logging.getLogger("pdf2md")
_logger.propagate = False


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:  # noqa: D401
        payload = getattr(record, "pdf2md_event", None)
        if payload is None:
            return super().format(record)
        return json.dumps(payload, ensure_ascii=False)


def _ensure_handler(log_file: str | None) -> None:
    """根据 options.log_file 动态 (重)配置 handler。幂等。"""
    # 移除旧 handler（保持一次只一个 stderr + 可选 file）
    for h in list(_logger.handlers):
        _logger.removeHandler(h)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(_JsonFormatter())
    _logger.addHandler(stderr_handler)

    if log_file:
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(_JsonFormatter())
        _logger.addHandler(fh)


def configure(level: str = "info", log_file: str | None = None) -> None:
    """由 entry.pdf_to_markdown 调用一次，配置日志通道。"""
    _ensure_handler(log_file)
    _logger.setLevel(_LEVEL_ORDER.get(level, 20))


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def new_trace_id() -> str:
    return uuid.uuid4().hex


def now_iso() -> str:
    """ISO-8601 时间戳（毫秒精度，含时区）。公开给外部构造 ObservabilityEvent 时用。"""
    return datetime.now(tz=timezone.utc).astimezone().isoformat(timespec="milliseconds")


# 内部旧调用兼容
_now_iso = now_iso


def emit(
    ctx: "TaskContext | None",
    event: str,
    stage: StageName,
    *,
    level: str = "info",
    page_index: int | None = None,
    elapsed_ms: int | None = None,
    **data,
) -> None:
    """构造事件并分发到日志 + ctx.events（仅关键事件）。"""
    ev = ObservabilityEvent(
        ts=_now_iso(),
        trace_id=ctx.trace_id if ctx is not None else "",
        stage=stage,
        event=event,
        level=level,
        page_index=page_index,
        elapsed_ms=elapsed_ms,
        data=dict(data),
    )

    # 写日志（按 level）
    py_level = _LEVEL_ORDER.get(level, 20)
    if py_level >= _logger.level:
        # 使用 extra 载荷，让 _JsonFormatter 直接拿到 dict
        _logger.log(py_level, "", extra={"pdf2md_event": asdict(ev)})

    # 附加到 ctx.events（仅关键事件，且 include_events=True）
    if (
        ctx is not None
        and event in _CRITICAL_EVENTS
        and getattr(ctx.options, "include_events", True)
    ):
        ctx.events.append(ev)


@contextmanager
def stage_timer(ctx: "TaskContext", stage: StageName):
    """成对发射 stage_start / stage_end，累加 ctx.stage_timings。"""
    t0 = time.monotonic()
    emit(ctx, "stage_start", stage)
    try:
        yield
    finally:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        prev = ctx.stage_timings.get(stage, 0)
        ctx.stage_timings[stage] = prev + elapsed_ms
        emit(ctx, "stage_end", stage, elapsed_ms=elapsed_ms)

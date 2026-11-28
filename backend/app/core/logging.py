"""结构化日志（计划书 §29）。

M6 起集中配置三个标准库轮转文件（UTF-8）：
- ``logs/app.log``：应用 INFO 及以上；
- ``logs/provider.log``：行情/新闻 provider、调查、重连相关 INFO 及以上；
- ``logs/error.log``：ERROR 及以上。

默认单文件 2 MiB、保留 3 个备份（``.1``/``.2``/``.3``），可用项目本地配置调整（有界校验）。
输出仍是 JSON Lines：timestamp / level / component / message，可按需附加 symbol / event_id /
provider / request_id 等白名单上下文键。

禁止记录 API key / cookie / token / password：格式化阶段统一脱敏；不记录新闻正文、
provider 原始响应、行情价格快照、完整 watchlist、HTTP body 或环境变量全集。

``setup_logging`` 幂等：同一目录/级别/阈值重复调用不会叠加 handler，也不会重复写同一条记录；
参数变化时会安全地关闭并移除上一次由本模块添加的 handler 后重建。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

_LOGGER_NAME = "mnr"

# 轮转默认值（M6 冻结）：2 MiB × 3 个备份
DEFAULT_LOG_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 3

# provider.log 收录的 logger 命名空间（行情/新闻 provider、调查、重连与广播）
PROVIDER_LOGGER_PREFIXES = (
    "mnr.pipeline",
    "mnr.providers",
    "mnr.investigator",
    "mnr.news_limiter",
    "mnr.watchlist_sync",
    "mnr.ws_hub",
)

# 形如 api_key=xxx / token: xxx / password=... 的键值对统一替换为 ***。
# 值的范围取到行尾：`Authorization=Bearer abc123`、`cookie=sessionid=deadbeef`
# 这类“多段值”也必须整段消失，不能只遮住第一个 token 而把其余部分写进日志。
_SENSITIVE_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|cookie|authorization)"
    r"\b\s*[=:]\s*[^\r\n]*"
)

# 允许通过 extra 附加的上下文键（白名单，避免意外字段进入日志）
_EXTRA_KEYS = (
    "symbol",
    "event_id",
    "provider",
    "request_id",
    "started_at_utc",
    "returned_items",
    "stored_items",
)

# 上一次生效的配置签名（幂等判据）
_ACTIVE_SIGNATURE: tuple | None = None


def _redact(text: str) -> str:
    text = re.sub(r"(?i)(https?://)[^/\\s@]+@", r"\1***@", text)
    text = re.sub(r"(?i)(api\.telegram\.org/bot)[^/\s]+", r"\1***", text)
    return _SENSITIVE_PATTERN.sub(lambda m: f"{m.group(1)}=***", text)


class JsonFormatter(logging.Formatter):
    """输出一行 JSON：timestamp / level / component / message + 白名单上下文。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "component": getattr(record, "component", "app"),
            "message": _redact(record.getMessage()),
        }
        for key in _EXTRA_KEYS:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = _redact(str(value))
        if record.exc_info:
            payload["exc_info"] = _redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


class LoggerPrefixFilter(logging.Filter):
    """只放行指定命名空间（含子 logger）的记录，用于 provider.log。"""

    def __init__(self, prefixes: tuple[str, ...]) -> None:
        super().__init__()
        self._prefixes = tuple(prefixes)

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging API
        name = record.name or ""
        return any(
            name == prefix or name.startswith(prefix + ".") for prefix in self._prefixes
        )


def get_logger(name: str = "") -> logging.Logger:
    """返回命名空间 logger：get_logger('main') -> 'mnr.main'。"""
    if name:
        return logging.getLogger(f"{_LOGGER_NAME}.{name}")
    return logging.getLogger(_LOGGER_NAME)


def _build_rotating_handler(
    path: Path,
    *,
    formatter: logging.Formatter,
    max_bytes: int,
    backup_count: int,
    level: int,
    filters: tuple[logging.Filter, ...] = (),
) -> RotatingFileHandler:
    handler = RotatingFileHandler(
        path,
        maxBytes=int(max_bytes),
        backupCount=int(backup_count),
        encoding="utf-8",
        delay=False,
    )
    handler.setLevel(level)
    handler.setFormatter(formatter)
    for item in filters:
        handler.addFilter(item)
    return handler


def setup_logging(
    log_dir: Path,
    level: str = "INFO",
    *,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
) -> None:
    """初始化结构化日志：控制台 + app.log + provider.log + error.log（幂等）。

    - 重复调用且参数相同：直接返回，不叠加 handler、不会重复记录；
    - 参数变化（目录/级别/阈值）：关闭并移除本模块添加的 handler 后按新参数重建；
    - 只使用标准库，UTF-8，轮转阈值与备份数来自调用方（默认 2 MiB × 3）。
    """
    global _ACTIVE_SIGNATURE

    log_dir = Path(log_dir)
    resolved_level = (level or "INFO").upper()
    signature = (
        str(log_dir.resolve()) if log_dir.exists() else str(log_dir),
        resolved_level,
        int(max_bytes),
        int(backup_count),
    )
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    root = logging.getLogger(_LOGGER_NAME)
    root.setLevel(resolved_level)

    if _ACTIVE_SIGNATURE == signature and root.handlers:
        return  # 幂等：同配置重复调用不叠加 handler

    # 参数变化或首次初始化：先清理本模块此前添加的 handler（不碰其他库的 handler）
    for handler in list(root.handlers):
        if getattr(handler, "_mnr_managed", False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # pragma: no cover - 关闭失败的兜底
                pass

    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = JsonFormatter()
    level_value = logging.getLevelName(resolved_level)
    if not isinstance(level_value, int):  # pragma: no cover - 非法 level 兜底
        level_value = logging.INFO

    console = logging.StreamHandler()
    console.setLevel(level_value)
    console.setFormatter(formatter)

    app_file = _build_rotating_handler(
        log_dir / "app.log",
        formatter=formatter,
        max_bytes=max_bytes,
        backup_count=backup_count,
        level=level_value,
    )
    provider_file = _build_rotating_handler(
        log_dir / "provider.log",
        formatter=formatter,
        max_bytes=max_bytes,
        backup_count=backup_count,
        level=level_value,
        filters=(LoggerPrefixFilter(PROVIDER_LOGGER_PREFIXES),),
    )
    error_file = _build_rotating_handler(
        log_dir / "error.log",
        formatter=formatter,
        max_bytes=max_bytes,
        backup_count=backup_count,
        level=logging.ERROR,
    )

    managed = (console, app_file, provider_file, error_file)
    for handler in managed:
        handler._mnr_managed = True  # type: ignore[attr-defined]
        root.addHandler(handler)
    _ACTIVE_SIGNATURE = signature


def active_log_files(log_dir: Path) -> tuple[Path, ...]:
    """返回三个日志文件路径（供 doctor/测试使用，不读取正文）。"""
    base = Path(log_dir)
    return (base / "app.log", base / "provider.log", base / "error.log")

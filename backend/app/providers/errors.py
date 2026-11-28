"""Provider 通用错误与稳定原因码（M8.1）。

设计原则：
- 每个 Provider 失败都必须能映射到一个**稳定、机器可读**的 reason_code，
  供 status API/UI 显示，且消息中**绝不允许**出现密钥、Authorization 头、
  带 token 的 URL query 或正文。
- 原因码是与 PM 冻结的契约（见 `PROVIDER_DATA_CONTRACT.md` §6），不得随意改名。
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

REASON_CREDENTIALS_MISSING = "credentials_missing"
REASON_CREDENTIALS_INVALID = "credentials_invalid"
REASON_RATE_LIMITED = "rate_limited"
REASON_TIMEOUT = "timeout"
REASON_PROVIDER_ERROR = "provider_error"
REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION = "insufficient_publish_time_precision"

#: 允许出现在对外状态里的原因码白名单（防止把任意字符串透传出去）。
KNOWN_REASON_CODES = frozenset(
    {
        REASON_CREDENTIALS_MISSING,
        REASON_CREDENTIALS_INVALID,
        REASON_RATE_LIMITED,
        REASON_TIMEOUT,
        REASON_PROVIDER_ERROR,
        REASON_INSUFFICIENT_PUBLISH_TIME_PRECISION,
    }
)


class ProviderError(Exception):
    """Provider 级失败的基类；message 必须可安全展示。"""

    def __init__(
        self,
        message: str,
        *,
        reason_code: str | None = None,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code or None
        self.retry_after_seconds = (
            float(retry_after_seconds) if retry_after_seconds is not None else None
        )


def classify_http_status(status: int) -> str:
    """HTTP 状态码 → 稳定原因码（不读取响应正文，避免泄露/污染）。"""
    if status in (401, 403):
        return REASON_CREDENTIALS_INVALID
    if status == 429:
        return REASON_RATE_LIMITED
    if status >= 500:
        return REASON_PROVIDER_ERROR
    return REASON_PROVIDER_ERROR


def redact_url(url: str) -> str:
    """去掉 query/fragment 的 URL，用于日志与状态消息（绝不打印 token）。"""
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        if not parsed.scheme or not parsed.hostname:
            return "[redacted URL]"
        host = parsed.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
    except ValueError:
        return "[redacted URL]"

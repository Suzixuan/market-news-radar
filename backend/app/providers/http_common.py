"""Provider HTTP 公共层（M8.1）：安全请求、状态码分类、大小上限、密钥不出现在 URL/日志。

- 只使用 `httpx`（已在 `requirements.lock.txt` 锁定；`wallstreetcn.py` 生产路径同样使用）。
- 客户端可由测试注入（`httpx.MockTransport`），因此契约测试零真实请求。
- 任何异常消息都不允许包含密钥、Authorization 头或带 token 的 query：
  消息里只使用 `redact_url()` 处理过的 URL。
"""

from __future__ import annotations

from typing import Any

from app.providers.errors import (
    REASON_CREDENTIALS_INVALID,
    REASON_RATE_LIMITED,
    REASON_TIMEOUT,
    ProviderError,
    classify_http_status,
    redact_url,
)

USER_AGENT = "market-news-radar/0.8 (local, no-opend)"


def read_retry_after(headers: Any) -> float | None:
    """从响应头解析 Retry-After（秒）；不存在/非法返回 None。"""
    try:
        raw = headers.get("Retry-After") if headers is not None else None
    except Exception:  # pragma: no cover - 防御
        return None
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except ValueError:
        from datetime import datetime, timezone
        from email.utils import parsedate_to_datetime
        try:
            retry_at = parsedate_to_datetime(str(raw).strip())
            if retry_at.tzinfo is None:
                return None
            return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
    if value < 0:
        return None
    return value


def raise_for_status(status: int, *, provider: str, url: str, headers: Any = None) -> None:
    """非 2xx → 带稳定 reason_code 的 ProviderError（不读取正文）。"""
    if 200 <= status < 300:
        return
    code = classify_http_status(status)
    if code == REASON_CREDENTIALS_INVALID:
        message = f"{provider} 鉴权失败（HTTP {status}）"
    elif code == REASON_RATE_LIMITED:
        message = f"{provider} 被限流（HTTP 429）"
    else:
        message = f"{provider} 请求失败（HTTP {status}）"
    raise ProviderError(
        f"{message} @ {redact_url(url)}",
        reason_code=code,
        retry_after_seconds=read_retry_after(headers),
    )


async def request_json(
    client: Any,
    method: str,
    url: str,
    *,
    provider: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    max_bytes: int = 2_000_000,
) -> Any:
    """发一次 JSON 请求，带响应体上限与统一错误分类。

    - 4xx/5xx → `raise_for_status`（带 reason_code）
    - 超时 → `timeout`
    - 响应过大/非 JSON → `provider_error`
    """
    import httpx

    try:
        response = await client.request(
            method,
            url,
            params=params,
            headers=headers,
        )
    except httpx.TimeoutException as exc:
        raise ProviderError(
            f"{provider} 请求超时 @ {redact_url(url)}",
            reason_code=REASON_TIMEOUT,
        ) from exc
    except ProviderError:
        raise
    except Exception as exc:  # 连接错误等
        raise ProviderError(
            f"{provider} 请求失败：{type(exc).__name__} @ {redact_url(url)}",
            reason_code="provider_error",
        ) from exc

    body = response.content or b""
    if len(body) > max_bytes:
        raise ProviderError(
            f"{provider} 响应超过大小上限（{len(body)} > {max_bytes}）",
            reason_code="provider_error",
        )
    raise_for_status(response.status_code, provider=provider, url=url, headers=response.headers)
    try:
        return response.json()
    except Exception as exc:
        raise ProviderError(
            f"{provider} 响应不是合法 JSON @ {redact_url(url)}",
            reason_code="provider_error",
        ) from exc


COMMON_PROXY_PORTS = (10808, 7892, 7890, 7891, 10809, 1080, 2080)


def system_proxy_port() -> int | None:
    """Port from the Windows system proxy setting, or None when unset/unreadable."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Internet Settings') as key:
            enabled, _ = winreg.QueryValueEx(key, 'ProxyEnable')
            server, _ = winreg.QueryValueEx(key, 'ProxyServer')
        if not enabled or not server:
            return None
        endpoint = str(server).split(';')[0].strip()
        if '=' in endpoint:            # per-protocol form: http=host:port;https=host:port
            endpoint = endpoint.split('=', 1)[1]
        return int(endpoint.rsplit(':', 1)[-1])
    except Exception:
        return None


def proxy_reachable(port: int | None = None) -> bool:
    """Is the local proxy actually listening?

    The machine sits behind a local proxy (127.0.0.1:10808) that dies with sleep or a
    WiFi drop. httpx reads the Windows system proxy by default and then every request
    fails with "All connection attempts failed" even though direct internet works.
    Only trust the environment while the proxy is alive.
    """
    import socket
    candidates = [port] if port else [system_proxy_port()]
    candidates = [c for c in candidates if c]
    if not candidates:
        candidates = list(COMMON_PROXY_PORTS)
    for candidate in candidates:
        try:
            with socket.create_connection(("127.0.0.1", candidate), timeout=2):
                return True
        except Exception:
            continue
    return False


def trust_env_for_proxy() -> bool:
    return proxy_reachable()


def make_async_client(*, timeout_seconds: float, client: Any = None) -> tuple[Any, bool]:
    """创建/复用一个 httpx.AsyncClient。

    返回 `(client, owns_client)`：`owns_client=False` 表示由调用方（测试）注入，
    provider 关闭时不得关闭它。
    """
    if client is not None:
        return client, False
    import httpx

    return (
        httpx.AsyncClient(
            timeout=timeout_seconds,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT},
            trust_env=trust_env_for_proxy(),
        ),
        True,
    )

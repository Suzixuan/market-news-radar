"""A side-effect-free Telegram sendMessage adapter.

Extracted and rewritten from ``send_telegram`` in the older
``send_daily_report.py`` (commit 5f418ef); this module keeps only outbound
delivery and does not import the legacy report/scheduler code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

import httpx


TELEGRAM_TEXT_LIMIT = 4096
DEFAULT_CHUNK_LIMIT = 3800


class DeliveryStatus(str, Enum):
    SENT = "sent"
    RETRY_WAIT = "retry_wait"
    FAILED_PERMANENT = "failed_permanent"
    DELIVERY_UNKNOWN = "delivery_unknown"


@dataclass(frozen=True)
class SendReceipt:
    message_id: int
    accepted_at: str


@dataclass(frozen=True)
class SendResult:
    status: DeliveryStatus
    receipts: tuple[SendReceipt, ...] = ()
    retry_after: int | None = None
    error: str | None = None
    disable_destination: bool = False

    @property
    def ok(self) -> bool:
        return self.status is DeliveryStatus.SENT


def split_telegram_text(text: str, limit: int = DEFAULT_CHUNK_LIMIT) -> list[str]:
    """Split text without changing a character, preferring paragraph/line/space boundaries."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= TELEGRAM_TEXT_LIMIT:
        raise ValueError("limit must be between 1 and 4096")
    if not text:
        return []

    chunks: list[str] = []
    start = 0
    while len(text) - start > limit:
        end = start + limit
        paragraph = text.rfind("\n\n", start, end)
        newline = text.rfind("\n", start, end)
        space = text.rfind(" ", start, end)
        if paragraph >= start:
            cut = paragraph + 2
        elif newline >= start:
            cut = newline + 1
        elif space >= start:
            cut = space + 1
        else:
            cut = end
        chunks.append(text[start:cut])
        start = cut
    chunks.append(text[start:])
    return chunks


class TelegramSender:
    """Send text only to the chat fixed at construction time."""

    def __init__(
        self,
        token: str,
        chat_id: str | int,
        *,
        client: httpx.AsyncClient | None = None,
        chunk_limit: int = DEFAULT_CHUNK_LIMIT,
        timeout: float = 20.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(token, str) or not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("invalid Telegram token; value suppressed")
        chat_text = str(chat_id)
        if isinstance(chat_id, bool) or not re.fullmatch(r"-?[1-9][0-9]*", chat_text):
            raise ValueError("Telegram chat must be a verified numeric ID")
        if isinstance(chunk_limit, bool) or not isinstance(chunk_limit, int) or not 1 <= chunk_limit <= TELEGRAM_TEXT_LIMIT:
            raise ValueError("chunk_limit must be between 1 and 4096")
        self._token = token
        self._chat_id = chat_text
        self._client = client
        self._chunk_limit = chunk_limit
        self._timeout = timeout
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def __repr__(self) -> str:
        return "TelegramSender(token=<redacted>, chat_id=<redacted>)"

    async def send_text(
        self,
        text: str,
        *,
        message_thread_id: int | None = None,
        reply_to_message_id: int | None = None,
    ) -> SendResult:
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if not text.strip():
            raise ValueError("text must not be blank")
        if message_thread_id is not None and (
            isinstance(message_thread_id, bool)
            or not isinstance(message_thread_id, int)
            or message_thread_id <= 0
        ):
            raise ValueError("message_thread_id must be a positive integer")
        if reply_to_message_id is not None and (
            isinstance(reply_to_message_id, bool)
            or not isinstance(reply_to_message_id, int)
            or reply_to_message_id <= 0
        ):
            raise ValueError("reply_to_message_id must be a positive integer")
        chunks = split_telegram_text(text, self._chunk_limit)
        receipts: list[SendReceipt] = []
        owned_client: httpx.AsyncClient | None = None
        client = self._client
        if client is None:
            owned_client = httpx.AsyncClient(timeout=self._timeout)
            client = owned_client

        try:
            for chunk in chunks:
                payload: dict[str, Any] = {
                    "chat_id": self._chat_id,
                    "text": chunk,
                    "link_preview_options": {"is_disabled": True},
                    "allow_paid_broadcast": False,
                }
                if message_thread_id is not None:
                    payload["message_thread_id"] = message_thread_id
                if reply_to_message_id is not None:
                    payload["reply_parameters"] = {
                        "message_id": reply_to_message_id,
                        "allow_sending_without_reply": True,
                    }
                url = f"https://api.telegram.org/bot{self._token}/sendMessage"
                try:
                    response = await client.post(url, json=payload)
                except (httpx.HTTPError, TimeoutError, OSError):
                    return SendResult(
                        DeliveryStatus.DELIVERY_UNKNOWN,
                        tuple(receipts),
                        error="delivery outcome is unknown",
                    )

                data: Any = None
                try:
                    data = response.json()
                except Exception:
                    if response.status_code == 429:
                        return SendResult(
                            DeliveryStatus.RETRY_WAIT,
                            tuple(receipts),
                            error="Telegram requested a retry",
                        )
                    if response.status_code in (401, 403) or 400 <= response.status_code < 500:
                        return SendResult(
                            DeliveryStatus.FAILED_PERMANENT,
                            tuple(receipts),
                            error="Telegram rejected the request",
                            disable_destination=response.status_code in (401, 403),
                        )
                    return SendResult(
                        DeliveryStatus.DELIVERY_UNKNOWN,
                        tuple(receipts),
                        error="invalid Telegram response",
                    )

                error_code = data.get("error_code") if isinstance(data, dict) else None
                if response.status_code == 429 or error_code == 429:
                    retry_after = _retry_after(data)
                    return SendResult(
                        DeliveryStatus.RETRY_WAIT,
                        tuple(receipts),
                        retry_after=retry_after,
                        error="Telegram requested a retry",
                    )
                if response.status_code in (401, 403) or error_code in (401, 403):
                    return SendResult(
                        DeliveryStatus.FAILED_PERMANENT,
                        tuple(receipts),
                        error="Telegram authentication or access was rejected",
                        disable_destination=True,
                    )
                if isinstance(error_code, int) and not isinstance(error_code, bool) and 400 <= error_code < 500:
                    return SendResult(
                        DeliveryStatus.FAILED_PERMANENT,
                        tuple(receipts),
                        error="Telegram rejected the request",
                        disable_destination=_should_disable_destination(data),
                    )
                if response.status_code >= 500 or response.status_code < 200 or response.status_code >= 300:
                    if 400 <= response.status_code < 500:
                        return SendResult(
                            DeliveryStatus.FAILED_PERMANENT,
                            tuple(receipts),
                            error="Telegram rejected the request",
                            disable_destination=False,
                        )
                    return SendResult(
                        DeliveryStatus.DELIVERY_UNKNOWN,
                        tuple(receipts),
                        error="delivery outcome is unknown",
                    )
                if not isinstance(data, dict) or data.get("ok") is not True:
                    if error_code in (401, 403):
                        return SendResult(
                            DeliveryStatus.FAILED_PERMANENT,
                            tuple(receipts),
                            error="Telegram authentication or access was rejected",
                            disable_destination=True,
                        )
                    return SendResult(
                        DeliveryStatus.DELIVERY_UNKNOWN,
                        tuple(receipts),
                        error="invalid Telegram response",
                    )

                result = data.get("result")
                if not isinstance(result, dict):
                    return SendResult(
                        DeliveryStatus.DELIVERY_UNKNOWN,
                        tuple(receipts),
                        error="invalid Telegram response",
                    )
                message_id = result.get("message_id")
                chat = result.get("chat")
                result_chat_id = chat.get("id") if isinstance(chat, dict) else None
                if (
                    isinstance(message_id, bool)
                    or not isinstance(message_id, int)
                    or message_id <= 0
                    or isinstance(result_chat_id, bool)
                    or not isinstance(result_chat_id, int)
                    or str(result_chat_id) != self._chat_id
                ):
                    return SendResult(
                        DeliveryStatus.DELIVERY_UNKNOWN,
                        tuple(receipts),
                        error="invalid Telegram response",
                    )
                accepted_at = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
                receipts.append(SendReceipt(message_id=message_id, accepted_at=accepted_at))
        finally:
            if owned_client is not None:
                await owned_client.aclose()

        return SendResult(DeliveryStatus.SENT, tuple(receipts))

    async def edit_text(self, message_id: int, text: str) -> SendResult:
        """Edit one previously accepted message; never creates a second notification."""
        if isinstance(message_id, bool) or not isinstance(message_id, int) or message_id <= 0:
            raise ValueError("message_id must be a positive integer")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must not be blank")
        if len(text) > TELEGRAM_TEXT_LIMIT:
            return SendResult(
                DeliveryStatus.FAILED_PERMANENT,
                error="edited Telegram text exceeds 4096 characters",
            )
        owned_client: httpx.AsyncClient | None = None
        client = self._client
        if client is None:
            owned_client = httpx.AsyncClient(timeout=self._timeout)
            client = owned_client
        payload = {
            "chat_id": self._chat_id,
            "message_id": message_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
        }
        try:
            try:
                response = await client.post(
                    f"https://api.telegram.org/bot{self._token}/editMessageText",
                    json=payload,
                )
            except (httpx.HTTPError, TimeoutError, OSError):
                return SendResult(
                    DeliveryStatus.DELIVERY_UNKNOWN,
                    error="edit outcome is unknown",
                )
            try:
                data = response.json()
            except Exception:
                data = None
            error_code = data.get("error_code") if isinstance(data, dict) else None
            if response.status_code == 429 or error_code == 429:
                return SendResult(
                    DeliveryStatus.RETRY_WAIT,
                    retry_after=_retry_after(data),
                    error="Telegram requested a retry",
                )
            if response.status_code in (401, 403) or error_code in (401, 403):
                return SendResult(
                    DeliveryStatus.FAILED_PERMANENT,
                    error="Telegram authentication or access was rejected",
                    disable_destination=True,
                )
            if (
                isinstance(error_code, int)
                and not isinstance(error_code, bool)
                and 400 <= error_code < 500
            ):
                return SendResult(
                    DeliveryStatus.FAILED_PERMANENT,
                    error="Telegram rejected the edit",
                    disable_destination=_should_disable_destination(data),
                )
            if response.status_code < 200 or response.status_code >= 300:
                return SendResult(
                    DeliveryStatus.FAILED_PERMANENT
                    if 400 <= response.status_code < 500
                    else DeliveryStatus.DELIVERY_UNKNOWN,
                    error="Telegram rejected the edit"
                    if 400 <= response.status_code < 500
                    else "edit outcome is unknown",
                )
            if not isinstance(data, dict) or data.get("ok") is not True:
                return SendResult(
                    DeliveryStatus.DELIVERY_UNKNOWN,
                    error="invalid Telegram edit response",
                )
            result = data.get("result")
            chat = result.get("chat") if isinstance(result, dict) else None
            result_message_id = result.get("message_id") if isinstance(result, dict) else None
            result_chat_id = chat.get("id") if isinstance(chat, dict) else None
            if result_message_id != message_id or str(result_chat_id) != self._chat_id:
                return SendResult(
                    DeliveryStatus.DELIVERY_UNKNOWN,
                    error="invalid Telegram edit response",
                )
            accepted_at = self._clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            return SendResult(
                DeliveryStatus.SENT,
                (SendReceipt(message_id=message_id, accepted_at=accepted_at),),
            )
        finally:
            if owned_client is not None:
                await owned_client.aclose()


def _retry_after(data: Any) -> int | None:
    if not isinstance(data, dict):
        return None
    parameters = data.get("parameters")
    value = parameters.get("retry_after") if isinstance(parameters, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _should_disable_destination(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    description = str(data.get("description") or "").lower()
    return any(
        marker in description
        for marker in ("chat not found", "bot was blocked", "not enough rights")
    )

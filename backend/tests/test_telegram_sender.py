from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from app.alerts.telegram import (
    DeliveryStatus,
    TelegramSender,
    split_telegram_text,
)


TOKEN = "123456:secret-token"
CHAT_ID = "987654"


def telegram_ok(message_id: int = 9, date: int = 1_700_000_000) -> dict[str, Any]:
    return {
        "ok": True,
        "result": {"message_id": message_id, "date": date, "chat": {"id": int(CHAT_ID)}},
    }


def make_sender(handler: Any, *, chunk_limit: int = 3800) -> tuple[TelegramSender, httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return (
        TelegramSender(
            TOKEN,
            CHAT_ID,
            client=client,
            chunk_limit=chunk_limit,
            clock=lambda: datetime(2026, 9, 25, tzinfo=timezone.utc),
        ),
        client,
    )


def send(sender: TelegramSender, text: str, **kwargs: Any):
    return asyncio.run(sender.send_text(text, **kwargs))


def test_success_uses_fixed_destination_and_safe_payload() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=telegram_ok())

    sender, client = make_sender(handler)
    try:
        text = "Quotes: ' \" <tag> & 雪 https://example.test/a?x=1&y=2"
        result = send(sender, text, message_thread_id=12, reply_to_message_id=34)
    finally:
        asyncio.run(client.aclose())

    assert result.ok is True
    assert result.status is DeliveryStatus.SENT
    assert result.receipts[0].message_id == 9
    assert result.receipts[0].accepted_at == "2026-09-25T00:00:00Z"
    assert len(seen) == 1
    assert str(seen[0].url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = json.loads(seen[0].content)
    assert payload == {
        "chat_id": CHAT_ID,
        "text": text,
        "link_preview_options": {"is_disabled": True},
        "allow_paid_broadcast": False,
        "message_thread_id": 12,
        "reply_parameters": {"message_id": 34, "allow_sending_without_reply": True},
    }
    assert "parse_mode" not in payload


def test_edit_updates_the_original_message_without_send_message() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=telegram_ok(message_id=77))

    sender, client = make_sender(handler)
    try:
        result = asyncio.run(sender.edit_text(77, "material AI update"))
    finally:
        asyncio.run(client.aclose())

    assert result.status is DeliveryStatus.SENT
    assert len(seen) == 1
    assert str(seen[0].url) == f"https://api.telegram.org/bot{TOKEN}/editMessageText"
    assert json.loads(seen[0].content) == {
        "chat_id": CHAT_ID,
        "message_id": 77,
        "text": "material AI update",
        "link_preview_options": {"is_disabled": True},
    }


def test_edit_http_200_with_business_400_is_permanent() -> None:
    sender, client = make_sender(
        lambda request: httpx.Response(
            200,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: message is not modified",
            },
        )
    )
    try:
        result = asyncio.run(sender.edit_text(77, "material AI update"))
    finally:
        asyncio.run(client.aclose())

    assert result.status is DeliveryStatus.FAILED_PERMANENT
    assert result.disable_destination is False
    assert "message is not modified" not in repr(result)


def test_edit_http_200_chat_not_found_disables_destination() -> None:
    sender, client = make_sender(
        lambda request: httpx.Response(
            200,
            json={
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: chat not found",
            },
        )
    )
    try:
        result = asyncio.run(sender.edit_text(77, "material AI update"))
    finally:
        asyncio.run(client.aclose())

    assert result.status is DeliveryStatus.FAILED_PERMANENT
    assert result.disable_destination is True


def test_split_is_stable_prefers_boundaries_and_preserves_all_characters() -> None:
    text = "one two\n\nthree four\nfive six seven eight"
    chunks = split_telegram_text(text, limit=12)
    assert chunks == split_telegram_text(text, limit=12)
    assert "".join(chunks) == text
    assert all(0 < len(chunk) <= 12 for chunk in chunks)
    assert chunks[0].endswith("\n\n")

    hard_cut = split_telegram_text("雪🙂abcdefgh", limit=4)
    assert "".join(hard_cut) == "雪🙂abcdefgh"
    assert all(len(chunk) <= 4 for chunk in hard_cut)


def test_blank_text_is_rejected_without_request() -> None:
    sender, client = make_sender(lambda request: pytest.fail("unexpected request"))
    try:
        with pytest.raises(ValueError, match="must not be blank"):
            send(sender, " \n\t ")
    finally:
        asyncio.run(client.aclose())


def test_429_returns_retry_wait_and_retry_after() -> None:
    sender, client = make_sender(
        lambda request: httpx.Response(
            429,
            json={"ok": False, "error_code": 429, "parameters": {"retry_after": 17}, "description": "sensitive"},
        )
    )
    try:
        result = send(sender, "hello")
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.RETRY_WAIT
    assert result.retry_after == 17
    assert "sensitive" not in repr(result)


@pytest.mark.parametrize("status", [401, 403])
def test_auth_and_access_errors_are_permanent(status: int) -> None:
    sender, client = make_sender(lambda request: httpx.Response(status, json={"ok": False}))
    try:
        result = send(sender, "hello")
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.FAILED_PERMANENT
    assert result.ok is False
    assert result.disable_destination is True


@pytest.mark.parametrize("error_code", [400, 401, 403])
def test_telegram_error_codes_are_classified_as_permanent(error_code: int) -> None:
    sender, client = make_sender(
        lambda request: httpx.Response(200, json={"ok": False, "error_code": error_code, "description": "private"})
    )
    try:
        result = send(sender, "hello")
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.FAILED_PERMANENT
    assert "private" not in repr(result)


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(500, json={"description": "contains secrets"}),
        lambda request: httpx.Response(200, content=b"not-json"),
        lambda request: (_ for _ in ()).throw(httpx.TimeoutException("timed out")),
    ],
    ids=["server-error", "invalid-json", "timeout"],
)
def test_uncertain_outcomes_are_delivery_unknown(handler: Any) -> None:
    sender, client = make_sender(handler)
    try:
        result = send(sender, "hello")
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.DELIVERY_UNKNOWN
    assert result.receipts == ()


def test_later_chunk_failure_keeps_accepted_receipt() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json=telegram_ok(message_id=111))
        return httpx.Response(503, json={"description": "must not escape"})

    sender, client = make_sender(handler, chunk_limit=5)
    try:
        result = send(sender, "abcdefghij")
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.DELIVERY_UNKNOWN
    assert [receipt.message_id for receipt in result.receipts] == [111]
    assert calls == 2


def test_repr_and_transport_failure_do_not_expose_url_or_secrets() -> None:
    captured_url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed to reach {request.url}", request=request)

    sender, client = make_sender(handler)
    try:
        result = send(sender, f"body {CHAT_ID}")
    finally:
        asyncio.run(client.aclose())

    combined = repr(sender) + repr(result) + str(result.error)
    assert captured_url not in combined
    assert TOKEN not in combined
    assert CHAT_ID not in combined
    assert f"body {CHAT_ID}" not in combined
    assert result.status is DeliveryStatus.DELIVERY_UNKNOWN


def test_receipt_target_mismatch_is_unknown() -> None:
    sender, client = make_sender(
        lambda request: httpx.Response(
            200,
            json={"ok": True, "result": {"message_id": 9, "chat": {"id": 111}}},
        )
    )
    try:
        result = send(sender, "hello")
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.DELIVERY_UNKNOWN


def test_deleted_reply_is_permanent_for_one_message_not_the_destination() -> None:
    sender, client = make_sender(
        lambda request: httpx.Response(
            400,
            json={
                "ok": False,
                "error_code": 400,
                "description": "message to be replied not found",
            },
        )
    )
    try:
        result = send(sender, "更新", reply_to_message_id=123)
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.FAILED_PERMANENT
    assert result.disable_destination is False


def test_chat_not_found_disables_the_fixed_destination() -> None:
    sender, client = make_sender(
        lambda request: httpx.Response(
            400,
            json={"ok": False, "error_code": 400, "description": "Bad Request: chat not found"},
        )
    )
    try:
        result = send(sender, "hello")
    finally:
        asyncio.run(client.aclose())
    assert result.status is DeliveryStatus.FAILED_PERMANENT
    assert result.disable_destination is True


def test_invalid_target_and_reply_parameters_are_rejected() -> None:
    with pytest.raises(ValueError):
        TelegramSender(TOKEN, "@username")
    sender, client = make_sender(lambda request: pytest.fail("unexpected request"))
    try:
        with pytest.raises(ValueError):
            send(sender, "hello", reply_to_message_id=0)
        with pytest.raises(ValueError):
            send(sender, "hello", message_thread_id=True)
    finally:
        asyncio.run(client.aclose())

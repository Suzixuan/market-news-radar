"""Isolated OpenNews comparison client. Never imported by production factories."""

from __future__ import annotations

from typing import Any

import httpx


class OpenNewsShadowClient:
    def __init__(self, *, base_url: str, token: str, transport=None) -> None:
        if not base_url.startswith("https://") or not token:
            raise ValueError("OpenNews shadow requires HTTPS base URL and local token")
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            timeout=15.0, transport=transport,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def search_ticker(self, ticker: str, *, limit: int = 20) -> dict[str, Any]:
        response = await self._client.post(
            f"{self.base_url}/open/news_search",
            json={"q": ticker.upper(), "limit": min(max(1, limit), 100), "page": 1},
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("OpenNews response is not an object")
        return payload

    async def close(self) -> None:
        await self._client.aclose()

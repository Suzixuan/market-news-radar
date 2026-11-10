"""M8.1 离线 stub server：本地模拟 Alpaca News / Finnhub News / Finnhub Quote。

用途：no-OpenD smoke —— 让 `-Mode cloud` 在没有真实凭证、没有公网的情况下走完整链路。
- 只监听 127.0.0.1，端口由命令行指定（默认 18990）；
- 绝不访问外部网络；
- 通过 /__control/* 控制“某个 provider 掉线/恢复”，用于验证失败隔离与恢复；
- 请求日志只记录方法/路径/状态/计数，**不记录任何密钥头**。

用法：python smoke-evidence/m8-1-stub-server.py --port 18990 [--log <path>]
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


class StubState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.alpaca_down = False
        self.finnhub_down = False
        self.counts: Counter[str] = Counter()
        self.quote_calls: Counter[str] = Counter()
        self.last_requests: list[dict] = []

    def set_state(self, *, alpaca: str | None, finnhub: str | None) -> None:
        with self.lock:
            if alpaca is not None:
                self.alpaca_down = alpaca.lower() in ("down", "fail", "off")
            if finnhub is not None:
                self.finnhub_down = finnhub.lower() in ("down", "fail", "off")

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "alpaca_down": self.alpaca_down,
                "finnhub_down": self.finnhub_down,
                "counts": dict(self.counts),
                "quote_calls": dict(self.quote_calls),
                "last_requests": self.last_requests[-20:],
            }


STATE = StubState()
NOW = datetime.now(timezone.utc)


def _iso_z(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _alpaca_articles(symbols: list[str], limit: int) -> list[dict]:
    """每个 symbol 一条**标题互不相同**的 stub 文章（避免被既有模糊去重合并为一条）。"""
    phrases = [
        "reports fourth quarter results and raises full-year outlook",
        "wins multi-year fiber supply contract with a hyperscaler",
        "announces a 2 billion dollar share repurchase program",
        "guides higher on accelerating AI data center demand",
        "opens a new optical component manufacturing line",
        "signs strategic partnership for 800G transceivers",
        "updates full-year revenue guidance after a strong quarter",
        "launches next-generation networking silicon platform",
        "expands capacity amid record customer orders",
        "appoints a new chief financial officer",
        "completes acquisition of a photonics startup",
        "declares a quarterly dividend increase",
    ]
    articles: list[dict] = []
    for index, symbol in enumerate(symbols):
        phrase = phrases[index % len(phrases)]
        published = NOW - timedelta(minutes=4 + index)
        articles.append(
            {
                "id": 900000 + index,
                "headline": f"{symbol} {phrase}",
                "author": "stub-newsroom",
                "created_at": _iso_z(published),
                "updated_at": _iso_z(published),
                "summary": f"{symbol} {phrase} (offline stub summary).",
                "content": "<p>stub content that must not be stored</p>",
                "symbols": [symbol],
                "source": "PR Newswire",
                "url": f"https://stub.invalid/{symbol.lower()}-{index}",
                "images": [],
            }
        )
    return articles[:limit]


def _finnhub_rows(symbol: str) -> list[dict]:
    published = NOW - timedelta(minutes=12)
    return [
        {
            "category": "company",
            "datetime": int(published.timestamp()),
            "headline": f"{symbol} announces supply agreement with major customer",
            "id": 500000 + abs(hash(symbol)) % 100000,
            "image": "https://stub.invalid/image.png",
            "related": symbol,
            "source": "Reuters",
            "summary": f"{symbol} signed a supply agreement (offline stub summary).",
            "url": f"https://stub.invalid/{symbol.lower()}-supply",
        }
    ]


class Handler(BaseHTTPRequestHandler):
    server_version = "mnr-stub/0.8"

    # ---- helpers ----

    def _send_json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, path: str, status: int, note: str = "") -> None:
        with STATE.lock:
            STATE.last_requests.append(
                {"path": path, "status": status, "note": note, "at": _iso_z(datetime.now(timezone.utc))}
            )
        line = json.dumps(
            {"path": path, "status": status, "note": note}, ensure_ascii=False
        )
        print(line, flush=True)

    def log_message(self, fmt: str, *args) -> None:  # 保持 quiet（不打印默认访问日志）
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}

        if path == "/__control/state":
            self._record(path, 200)
            self._send_json(STATE.snapshot())
            return
        if path == "/__control/set":
            STATE.set_state(alpaca=query.get("alpaca"), finnhub=query.get("finnhub"))
            self._record(path, 200, json.dumps(query, ensure_ascii=False))
            self._send_json(STATE.snapshot())
            return
        if path == "/__control/reset_counts":
            with STATE.lock:
                STATE.counts.clear()
                STATE.quote_calls.clear()
                STATE.last_requests.clear()
            self._record(path, 200)
            self._send_json({"ok": True})
            return

        if path == "/v1beta1/news":
            if not (self.headers.get("APCA-API-KEY-ID") and self.headers.get("APCA-API-SECRET-KEY")):
                self._record(path, 401, "missing alpaca headers")
                self._send_json({"message": "unauthorized"}, status=401)
                return
            if STATE.alpaca_down:
                self._record(path, 503, "alpaca stub down")
                self._send_json({"message": "stub alpaca down"}, status=503)
                return
            symbols = [s.strip().upper() for s in (query.get("symbols") or "").split(",") if s.strip()]
            limit = int(query.get("limit") or 10)
            page_token = query.get("page_token")
            with STATE.lock:
                STATE.counts["alpaca_news"] += 1
            self._record(path, 200, f"symbols={','.join(symbols)}")
            if page_token:  # 第二页明确返回空，避免无界翻页
                self._send_json({"news": [], "next_page_token": None})
                return
            self._send_json({"news": _alpaca_articles(symbols, limit), "next_page_token": None})
            return

        if path == "/api/v1/company-news":
            if not self.headers.get("X-Finnhub-Token"):
                self._record(path, 401, "missing finnhub token header")
                self._send_json({"error": "unauthorized"}, status=401)
                return
            if STATE.finnhub_down:
                self._record(path, 503, "finnhub stub down")
                self._send_json({"error": "stub finnhub down"}, status=503)
                return
            symbol = (query.get("symbol") or "").strip().upper()
            with STATE.lock:
                STATE.counts["finnhub_news"] += 1
            self._record(path, 200, f"symbol={symbol}")
            self._send_json(_finnhub_rows(symbol) if symbol else [])
            return

        if path == "/api/v1/quote":
            if not self.headers.get("X-Finnhub-Token"):
                self._record(path, 401, "missing finnhub token header")
                self._send_json({"error": "unauthorized"}, status=401)
                return
            if STATE.finnhub_down:
                self._record(path, 503, "finnhub stub down")
                self._send_json({"error": "stub finnhub down"}, status=503)
                return
            symbol = (query.get("symbol") or "").strip().upper()
            with STATE.lock:
                STATE.counts["finnhub_quote"] += 1
                STATE.quote_calls[symbol] += 1
            # 价格稳定（不做大幅跳变），避免在 smoke 中触发无关 MoveEvent
            base = 100.0 + (abs(hash(symbol)) % 400) / 10.0
            self._record(path, 200, f"symbol={symbol}")
            self._send_json(
                {
                    "c": base + 0.2,
                    "d": 0.2,
                    "dp": 0.2,
                    "h": base + 0.5,
                    "l": base - 0.5,
                    "o": base,
                    "pc": base,
                    "t": int(time.time()),
                }
            )
            return

        self._record(path, 404, "unknown path")
        self._send_json({"error": "not found"}, status=404)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18990)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(json.dumps({"stub": "ready", "host": args.host, "port": args.port}), flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

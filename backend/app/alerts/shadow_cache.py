"""Derived result cache. Identity belongs to the existing Story layer."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Mapping

from app.models.news import NewsItem


def factual_version(item: NewsItem) -> str:
    """Derived facts digest inside an existing Story, not a new Story identity."""
    return hashlib.sha256(json.dumps([item.title, item.raw_text or ""],
                                    ensure_ascii=False).encode()).hexdigest()


def decision_scope(payload: Mapping[str, Any]) -> dict:
    article = payload["article"]
    relations = sorted(article["candidate_relations"], key=lambda row: row["symbol"])
    return {"input_scope": article["input_scope"], "candidate_relations": relations,
            "source": article.get("source"), "published_at_utc": article.get("published_at_utc"),
            "source_updated_at_utc": article.get("source_updated_at_utc"),
            "previous_notified_facts": payload.get("previous_notified_facts", [])}


def cache_key(*, model_version: str, prompt_version: str, task_type: str,
              story_id: str, content_version: str, input_scope: Mapping[str, Any],
              theme_config_version: str | None = None) -> str:
    if task_type not in ("single_event", "theme_evidence") or not story_id or not content_version:
        raise ValueError("invalid_cache_identity")
    if task_type == "theme_evidence" and not theme_config_version:
        raise ValueError("theme_config_version_required")
    payload = [model_version, prompt_version, task_type, story_id, content_version,
               input_scope, theme_config_version if task_type == "theme_evidence" else None]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


class ShadowCache:
    def __init__(self, path: Path):
        self.path = Path(path)

    def get(self, key: str) -> dict | None:
        if not self.path.exists():
            return None
        with sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
            row = conn.execute("SELECT result_json FROM quality_result_cache WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        result = json.loads(row[0])
        if not isinstance(result, dict):
            raise ValueError("invalid_cached_result_object")
        return result

    def put(self, key: str, result: Mapping[str, Any]) -> None:
        # Only validated successful results are provided by the shadow runner.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS quality_result_cache (key TEXT PRIMARY KEY, result_json TEXT NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO quality_result_cache VALUES (?,?)",
                         (key, json.dumps(dict(result), ensure_ascii=False, sort_keys=True)))

"""Finnhub free-tier market news + per-watchlist company news.
Skipped silently when FINNHUB_KEY isn't set."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone, timedelta

import requests

from models import NewsItem


BASE = "https://finnhub.io/api/v1"


def _get(path: str, params: dict, api_key: str) -> list | dict | None:
    params = {**params, "token": api_key}
    for attempt in range(3):
        try:
            resp = requests.get(f"{BASE}{path}", params=params, timeout=20)
            if resp.status_code == 429:
                time.sleep(2 ** attempt)
                continue
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            if attempt == 2:
                print(f"  ! finnhub {path}: {e}")
                return None
            time.sleep(2 ** attempt)
    return None


def fetch_finnhub(
    category: str,
    watchlist: list[str],
    max_items: int,
    window_start: datetime,
    api_key: str | None = None,
) -> list[NewsItem]:
    api_key = api_key or os.environ.get("FINNHUB_KEY")
    if not api_key:
        print("  · finnhub      (skipped — no FINNHUB_KEY)")
        return []

    out: list[NewsItem] = []

    # 1. Market-wide news
    market = _get("/news", {"category": category}, api_key) or []
    market_added = 0
    for item in market[:max_items]:
        ts = item.get("datetime")
        if not isinstance(ts, (int, float)):
            continue
        published = datetime.fromtimestamp(ts, tz=timezone.utc)
        if published < window_start:
            continue
        title = (item.get("headline") or "").strip()
        if not title:
            continue
        out.append(NewsItem(
            source=f"finnhub:{category}",
            title=title,
            url=item.get("url") or "",
            published_at=published,
            summary=(item.get("summary") or "")[:400],
        ))
        market_added += 1
    print(f"  · finnhub:{category:<8} {market_added:>3} items")

    # 2. Per-watchlist company news. Keeps the watchlist guaranteed even when general
    # feeds miss ticker mentions entirely.
    from_d = window_start.date().isoformat()
    to_d = (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat()
    co_added = 0
    for t in watchlist:
        company = _get(
            "/company-news",
            {"symbol": t, "from": from_d, "to": to_d},
            api_key,
        ) or []
        for item in company[:10]:
            ts = item.get("datetime")
            if not isinstance(ts, (int, float)):
                continue
            published = datetime.fromtimestamp(ts, tz=timezone.utc)
            if published < window_start:
                continue
            title = (item.get("headline") or "").strip()
            if not title:
                continue
            out.append(NewsItem(
                source=f"finnhub:co:{t}",
                title=title,
                url=item.get("url") or "",
                published_at=published,
                summary=(item.get("summary") or "")[:400],
                tickers=[t],
            ))
            co_added += 1
        time.sleep(0.1)  # 60 req/min free tier
    print(f"  · finnhub:company-news {co_added:>3} items")
    return out

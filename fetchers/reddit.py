"""Fetch hot posts from relevant subreddits via the public JSON endpoint.
No auth required, but reddit does rate-limit anonymous clients — use a descriptive User-Agent."""
from __future__ import annotations

from datetime import datetime, timezone

import requests

from models import NewsItem


def fetch_reddit(
    subreddits: list[str],
    user_agent: str,
    top_n_per_sub: int = 15,
    window_start: datetime | None = None,
) -> list[NewsItem]:
    out: list[NewsItem] = []
    # Reddit's anti-bot on www.reddit.com/*.json tightened in 2024 — 403s generic clients.
    # old.reddit.com uses a different edge config and still serves .json to simple requests.
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json",
    }
    for sub in subreddits:
        url = f"https://old.reddit.com/r/{sub}/hot.json?limit={top_n_per_sub}"
        try:
            resp = requests.get(url, headers=headers, timeout=20)
            if resp.status_code == 429:
                print(f"  ! reddit r/{sub}: rate limited, skipping")
                continue
            if resp.status_code == 403:
                print(f"  ! reddit r/{sub}: 403 blocked — try setting a unique User-Agent in config or auth via OAuth")
                continue
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            print(f"  ! reddit r/{sub}: {e}")
            continue

        children = (data.get("data") or {}).get("children") or []
        count = 0
        for child in children:
            post = child.get("data") or {}
            if post.get("stickied"):
                continue
            title = (post.get("title") or "").strip()
            if not title:
                continue
            created = post.get("created_utc")
            if not isinstance(created, (int, float)):
                continue
            published = datetime.fromtimestamp(created, tz=timezone.utc)
            if window_start and published < window_start:
                continue
            # Drop pure self-promo / low-signal posts: very low-score items aren't worth surfacing.
            # Threshold is deliberately low — filtering too hard loses breaking news.
            if (post.get("score") or 0) < 20:
                continue
            permalink = post.get("permalink") or ""
            summary = (post.get("selftext") or "")[:400]
            out.append(NewsItem(
                source=f"reddit:{sub}",
                title=title,
                url=f"https://www.reddit.com{permalink}",
                published_at=published,
                summary=summary,
                extra={"score": post.get("score"), "comments": post.get("num_comments")},
            ))
            count += 1
        print(f"  · reddit r/{sub:<18} {count:>3} items")
    return out

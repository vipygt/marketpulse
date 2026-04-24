"""Fetch headlines from configured RSS feeds. Runs feeds concurrently."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any

import feedparser

from models import NewsItem


# feedparser does its own HTTP with a low default UA; some CDNs (notably WSJ/FT)
# 403 on that. A real browser UA avoids the block without doing anything fancy.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def _parse_entry_date(entry: Any) -> datetime:
    """Pick the best timestamp field from a feed entry, fall back to now."""
    for key in ("published_parsed", "updated_parsed"):
        t = getattr(entry, key, None) or (entry.get(key) if hasattr(entry, "get") else None)
        if t:
            try:
                return datetime(*t[:6], tzinfo=timezone.utc)
            except (TypeError, ValueError):
                pass
    return datetime.now(timezone.utc)


def _fetch_one(feed_cfg: dict, window_start: datetime) -> list[NewsItem]:
    name = feed_cfg["name"]
    url = feed_cfg["url"]
    try:
        parsed = feedparser.parse(url, agent=USER_AGENT, request_headers={"User-Agent": USER_AGENT})
    except Exception as e:
        print(f"  ! rss {name}: {e}")
        return []

    if parsed.bozo and not parsed.entries:
        # bozo alone is fine (many feeds have minor XML quirks); only worry when we got zero entries
        print(f"  ! rss {name}: parse error {parsed.bozo_exception}")
        return []

    items: list[NewsItem] = []
    for entry in parsed.entries:
        published = _parse_entry_date(entry)
        if published < window_start:
            continue
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        summary = (entry.get("summary") or entry.get("description") or "").strip()
        # feedparser sometimes returns HTML in summary; strip tags crudely — we only need text for matching
        if "<" in summary:
            import re
            summary = re.sub(r"<[^>]+>", " ", summary)
            summary = re.sub(r"\s+", " ", summary).strip()
        items.append(NewsItem(
            source=f"rss:{name}",
            title=title,
            url=(entry.get("link") or "").strip(),
            published_at=published,
            summary=summary[:400],
        ))
    return items


def fetch_rss(feeds: list[dict], window_start: datetime) -> list[NewsItem]:
    """Fetch all feeds concurrently. feeds is a list of {name, url} dicts."""
    if not feeds:
        return []

    all_items: list[NewsItem] = []
    with ThreadPoolExecutor(max_workers=min(8, len(feeds))) as ex:
        futures = {ex.submit(_fetch_one, f, window_start): f["name"] for f in feeds}
        for fut in as_completed(futures):
            name = futures[fut]
            try:
                items = fut.result()
            except Exception as e:
                print(f"  ! rss {name} unexpected error: {e}")
                items = []
            all_items.extend(items)
            print(f"  · rss {name:<32} {len(items):>3} items")
    return all_items

"""Fetch recent tweets from configured news accounts via TwitterAPI.io.
Reuses koltracker's TwitterAPIClient — we add koltracker to sys.path at runtime."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from typing import Iterable

from models import NewsItem


def _import_koltracker_client():
    """Locate koltracker at ../koltracker and import its TwitterAPIClient.
    Keeps us from duplicating 100 lines of pagination/retry logic."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sibling = os.path.normpath(os.path.join(here, "..", "koltracker"))
    if sibling not in sys.path:
        sys.path.insert(0, sibling)
    from twitter_client import TwitterAPIClient, parse_tweet_date  # type: ignore
    return TwitterAPIClient, parse_tweet_date


def fetch_twitter(
    accounts: list[str],
    max_per_account: int,
    window_start: datetime,
    api_key: str | None = None,
) -> list[NewsItem]:
    api_key = api_key or os.environ.get("TWITTERAPI_IO_KEY")
    if not api_key:
        print("  · twitter      (skipped — no TWITTERAPI_IO_KEY)")
        return []

    try:
        TwitterAPIClient, parse_tweet_date = _import_koltracker_client()
    except ImportError as e:
        print(f"  ! twitter: cannot import koltracker client: {e}")
        return []

    client = TwitterAPIClient(api_key)
    out: list[NewsItem] = []

    for account in accounts:
        tweets = client.get_user_tweets(
            account,
            max_tweets=max_per_account,
            stop_before=window_start,
        )
        count = 0
        for tw in tweets:
            text = (tw.get("text") or "").strip()
            if not text:
                continue
            # Drop retweets — they'd double-count news that the original account already posted
            if text.startswith("RT @") or tw.get("retweeted_tweet"):
                continue
            created = parse_tweet_date(tw.get("createdAt", ""))
            if created is None or created < window_start:
                continue
            tid = str(tw.get("id", ""))
            url = tw.get("url") or f"https://x.com/{account}/status/{tid}"
            # For twitter, the "title" is the tweet text itself (capped); news accounts
            # already write in headline style so this works well for matching.
            out.append(NewsItem(
                source=f"twitter:@{account}",
                title=text[:280],
                url=url,
                published_at=created,
                summary=text[:500] if len(text) > 280 else "",
            ))
            count += 1
        print(f"  · twitter @{account:<18} {count:>3} items")

    return out

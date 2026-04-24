#!/usr/bin/env python3
"""MarketPulse — US equity daily news digest.

Collects headlines from RSS + Yahoo Finance + Reddit + Finnhub + Twitter news accounts,
extracts tickers and sector signals, and pushes a digest to Telegram.

Run:   python tracker.py
Test:  python tracker.py --dry-run
       python tracker.py --dry-run --only=rss,yfinance
Env:   TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, (optional) TWITTERAPI_IO_KEY, FINNHUB_KEY
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

from aggregator import aggregate
from extractor import build_universe, enrich
from fetchers.finnhub import fetch_finnhub
from fetchers.reddit import fetch_reddit
from fetchers.rss import fetch_rss
from fetchers.twitter import fetch_twitter
from fetchers.yfinance_movers import fetch_market_snapshot, fetch_watchlist_news
from models import NewsItem
from notifier import TelegramNotifier
from summarizer import collect_items_to_summarize, summarize


def load_config(path: str = "config.yaml") -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def require_env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        print(f"ERROR: missing required env var {name}", file=sys.stderr)
        sys.exit(1)
    return v


def main() -> int:
    parser = argparse.ArgumentParser(description="US market daily news digest")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="抓取+聚合照常做，摘要只打印到终端、不发 Telegram。",
    )
    parser.add_argument(
        "--only",
        default="",
        help="逗号分隔，只跑这些源（rss,yfinance,reddit,finnhub,twitter）。调试用。",
    )
    parser.add_argument(
        "--no-summarize",
        action="store_true",
        help="跳过 Gemini 中文要点生成（即使 config 里开了）。省 API 调用。",
    )
    args = parser.parse_args()

    load_dotenv()
    config = load_config(os.environ.get("CONFIG_PATH", "config.yaml"))

    if args.dry_run:
        bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    else:
        bot_token = require_env("TELEGRAM_BOT_TOKEN")
        chat_id = require_env("TELEGRAM_CHAT_ID")

    tz = ZoneInfo(config.get("timezone", "UTC"))
    lookback_hours = int(config.get("lookback_hours", 24))
    now_utc = datetime.now(timezone.utc)
    window_start = now_utc - timedelta(hours=lookback_hours)

    print(f"▶  window: {window_start.isoformat()} → {now_utc.isoformat()}")

    watchlist_meta: dict[str, str] = dict(config.get("watchlist") or {})
    watchlist = list(watchlist_meta.keys())
    sectors_cfg: dict = config.get("sectors") or {}
    macro_keywords: list[str] = config.get("macro_keywords_en") or []

    only = {s.strip() for s in args.only.split(",") if s.strip()}
    def enabled(src_name: str) -> bool:
        cfg_on = (config.get("sources", {}).get(src_name) or {}).get("enabled", True)
        return cfg_on and (not only or src_name in only)

    # -- Fetch --------------------------------------------------------
    items: list[NewsItem] = []
    snapshot = None

    print("\n▶  fetching…")
    if enabled("rss"):
        feeds = (config["sources"]["rss"].get("feeds") or [])
        items.extend(fetch_rss(feeds, window_start))

    if enabled("yfinance"):
        yf_cfg = config["sources"]["yfinance"]
        sector_etfs = [s.get("etf") for s in sectors_cfg.values() if s.get("etf")]
        snapshot = fetch_market_snapshot(
            watchlist=watchlist,
            sector_etfs=sector_etfs,
            top_movers_n=int(yf_cfg.get("top_movers_n", 10)),
            min_market_cap=float(yf_cfg.get("min_market_cap_usd", 2_000_000_000)),
        )
        print(f"  · yfinance snapshot  indices={len(snapshot.indices)} etfs={len(snapshot.sector_etfs)} watchlist={len(snapshot.watchlist_quotes)}")
        yahoo_news = fetch_watchlist_news(watchlist, window_start)
        print(f"  · yahoo per-ticker news   {len(yahoo_news)} items")
        items.extend(yahoo_news)

    if enabled("reddit"):
        r_cfg = config["sources"]["reddit"]
        items.extend(fetch_reddit(
            subreddits=r_cfg.get("subreddits") or [],
            user_agent=r_cfg.get("user_agent") or "marketpulse/0.1",
            top_n_per_sub=int(r_cfg.get("top_n_per_sub", 15)),
            window_start=window_start,
        ))

    if enabled("finnhub"):
        f_cfg = config["sources"]["finnhub"]
        items.extend(fetch_finnhub(
            category=f_cfg.get("category", "general"),
            watchlist=watchlist,
            max_items=int(f_cfg.get("max_items", 30)),
            window_start=window_start,
        ))

    if enabled("twitter"):
        t_cfg = config["sources"]["twitter"]
        items.extend(fetch_twitter(
            accounts=t_cfg.get("accounts") or [],
            max_per_account=int(t_cfg.get("max_tweets_per_account", 40)),
            window_start=window_start,
        ))

    # -- Enrich -------------------------------------------------------
    universe, ticker_sectors = build_universe(watchlist, sectors_cfg)
    enrich(items, universe, ticker_sectors, macro_keywords)
    total_with_tickers = sum(1 for it in items if it.tickers)
    total_with_macro = sum(1 for it in items if it.macro_hits)
    print(f"\n▶  enriched {len(items)} items · {total_with_tickers} with tickers · {total_with_macro} with macro hits")

    # -- Aggregate ----------------------------------------------------
    notify_cfg = config.get("notify") or {}
    bundle = aggregate(
        items,
        watchlist=watchlist,
        sectors_cfg=sectors_cfg,
        snapshot=snapshot,
        sector_heat_threshold=int(config.get("sector_heat_threshold", 3)),
        sector_etf_move_pct=float(config.get("sector_etf_move_pct", 2.0)),
        cross_source_threshold=int(config.get("cross_source_threshold", 2)),
        max_per_section=int(notify_cfg.get("max_news_per_section", 8)),
    )
    print(f"▶  watchlist hits: {len(bundle.watchlist_hits)}")
    print(f"▶  hot sectors:    {len(bundle.sector_heat)}")
    print(f"▶  cross-source:   {len(bundle.cross_source_tickers)}")
    print(f"▶  macro buckets:  {len(bundle.macro_events)}")

    # -- Summarize (Chinese takeaways via Gemini) ---------------------
    summarize_cfg = config.get("summarize") or {}
    if summarize_cfg.get("enabled", False) and not args.no_summarize:
        to_summarize = collect_items_to_summarize(bundle)
        print(f"\n▶  summarizing {len(to_summarize)} items for CN takeaways…")
        summarize(to_summarize, model=summarize_cfg.get("model", "gemini-2.5-flash"))

    # -- Notify -------------------------------------------------------
    notifier = TelegramNotifier(bot_token, chat_id, dry_run=args.dry_run)
    notifier.send_digest(
        bundle=bundle,
        snapshot=snapshot,
        watchlist_meta=watchlist_meta,
        sectors_cfg=sectors_cfg,
        window_start=window_start.astimezone(tz),
        window_end=now_utc.astimezone(tz),
        show_top_movers=bool(notify_cfg.get("show_top_movers", True)),
        show_sector_etfs=bool(notify_cfg.get("show_sector_etfs", True)),
    )
    print("✓  digest printed (dry-run)" if args.dry_run else "✓  digest sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())

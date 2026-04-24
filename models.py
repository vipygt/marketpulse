"""Shared dataclasses. All fetchers produce NewsItem; yfinance additionally produces MarketSnapshot."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class NewsItem:
    """One piece of news from any source. Tickers filled in later by extractor."""
    source: str          # e.g. "rss:CNBC", "twitter:@DeItaone", "reddit:wsb", "finnhub", "yfinance:news"
    title: str           # original English headline (preserved as-is)
    url: str
    published_at: datetime
    summary: str = ""
    tickers: list[str] = field(default_factory=list)   # filled by extractor
    sectors: list[str] = field(default_factory=list)   # filled by extractor
    macro_hits: list[str] = field(default_factory=list)  # keywords matched
    summary_cn: str = ""                                # filled by summarizer (Gemini), optional
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Mover:
    ticker: str
    name: str
    price: float
    change_pct: float
    market_cap: float | None = None


@dataclass
class SectorSnapshot:
    key: str
    name_cn: str
    etf: str | None
    etf_change_pct: float | None
    hit_tickers: list[str]        # tickers from this sector mentioned in today's news
    news_count: int               # news items referencing sector tickers


@dataclass
class MarketSnapshot:
    """Yfinance-derived market overview."""
    as_of: datetime
    indices: dict[str, float]                      # {"S&P 500": -0.3, "Nasdaq": 0.4, ...}
    top_gainers: list[Mover]
    top_losers: list[Mover]
    watchlist_quotes: list[Mover]                  # watchlist tickers w/ daily change
    sector_etfs: dict[str, float]                  # {"SMH": 2.3, "XLE": -0.1}

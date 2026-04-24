"""Yfinance-derived market snapshot: indices, sector ETFs, watchlist quotes, top movers.

We deliberately avoid yfinance.screener (scraper-based, often broken). Instead we pull
explicit quote lists and compute movers from the watchlist + sector universes ourselves.
For a real 'top gainers S&P' list, wire in Finnhub or pay for a screener — that's
intentionally out of scope here.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

import yfinance as yf

from models import MarketSnapshot, Mover, NewsItem


# The three headline US indices. ^GSPC = S&P 500, ^IXIC = Nasdaq Composite, ^DJI = Dow.
INDEX_TICKERS = {
    "^GSPC": "S&P 500",
    "^IXIC": "Nasdaq",
    "^DJI": "Dow Jones",
    "^RUT": "Russell 2000",
    "^VIX": "VIX",
}


def _chunked(seq: list[str], size: int) -> Iterable[list[str]]:
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


def _safe_pct_change(info_like: dict) -> float | None:
    """yfinance 'fast_info' / 'info' are flaky; pull the daily change robustly."""
    last = info_like.get("lastPrice") or info_like.get("last_price") or info_like.get("regularMarketPrice")
    prev = info_like.get("previousClose") or info_like.get("previous_close") or info_like.get("regularMarketPreviousClose")
    if not last or not prev:
        return None
    try:
        return (float(last) - float(prev)) / float(prev) * 100
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _fetch_quotes(tickers: list[str]) -> dict[str, dict]:
    """Return {ticker: {price, prev_close, change_pct, name, market_cap}}."""
    out: dict[str, dict] = {}
    if not tickers:
        return out
    # yf.Tickers chokes on >~50 at once; chunk to be safe
    for chunk in _chunked(tickers, 30):
        try:
            batch = yf.Tickers(" ".join(chunk))
        except Exception as e:
            print(f"  ! yfinance batch init failed: {e}")
            continue
        for t in chunk:
            try:
                tk = batch.tickers.get(t) or yf.Ticker(t)
                fi = dict(tk.fast_info) if hasattr(tk, "fast_info") else {}
                pct = _safe_pct_change(fi)
                name = ""
                try:
                    name = (tk.info or {}).get("shortName") or (tk.info or {}).get("longName") or ""
                except Exception:
                    pass  # .info can raise on delisted/invalid symbols; name is cosmetic
                out[t] = {
                    "price": fi.get("lastPrice") or fi.get("last_price") or 0.0,
                    "prev_close": fi.get("previousClose") or fi.get("previous_close") or 0.0,
                    "change_pct": pct,
                    "name": name,
                    "market_cap": fi.get("marketCap") or fi.get("market_cap"),
                }
            except Exception as e:
                print(f"  ! yfinance {t}: {e}")
    return out


def fetch_market_snapshot(
    watchlist: list[str],
    sector_etfs: list[str],
    top_movers_n: int = 10,
    min_market_cap: float = 2_000_000_000,
) -> MarketSnapshot:
    """Pull indices, ETFs, watchlist quotes, and compute top movers from watchlist + sectors."""
    index_quotes = _fetch_quotes(list(INDEX_TICKERS.keys()))
    etf_quotes = _fetch_quotes(sector_etfs)
    watch_quotes = _fetch_quotes(watchlist)

    indices = {
        INDEX_TICKERS[t]: q["change_pct"]
        for t, q in index_quotes.items()
        if q.get("change_pct") is not None
    }

    etfs = {
        t: q["change_pct"]
        for t, q in etf_quotes.items()
        if q.get("change_pct") is not None
    }

    watchlist_movers = [
        Mover(
            ticker=t,
            name=q.get("name") or t,
            price=q.get("price") or 0.0,
            change_pct=q.get("change_pct") or 0.0,
            market_cap=q.get("market_cap"),
        )
        for t, q in watch_quotes.items()
        if q.get("change_pct") is not None
    ]
    watchlist_movers.sort(key=lambda m: m.change_pct, reverse=True)

    # Movers are computed over the watchlist universe (small and curated).
    # Filtering by market_cap still useful because some of the "watchlist" is
    # actually an ETF (DRAM) that we don't want as a 'top gainer'.
    eligible = [m for m in watchlist_movers if (m.market_cap or 0) >= min_market_cap]
    top_gainers = eligible[:top_movers_n]
    top_losers = sorted(eligible, key=lambda m: m.change_pct)[:top_movers_n]

    return MarketSnapshot(
        as_of=datetime.now(timezone.utc),
        indices=indices,
        top_gainers=top_gainers,
        top_losers=top_losers,
        watchlist_quotes=watchlist_movers,
        sector_etfs=etfs,
    )


def fetch_watchlist_news(watchlist: list[str], window_start, per_ticker_limit: int = 5) -> list[NewsItem]:
    """Pull per-ticker news from Yahoo Finance (yf.Ticker.news). Slower than RSS but
    catches company-specific items that general feeds miss."""
    out: list[NewsItem] = []
    for t in watchlist:
        try:
            tk = yf.Ticker(t)
            raw = tk.news or []
        except Exception as e:
            print(f"  ! yahoo news {t}: {e}")
            continue
        for item in raw[:per_ticker_limit]:
            # yfinance sometimes nests payload under 'content', sometimes flat
            content = item.get("content") or item
            title = content.get("title") or item.get("title") or ""
            if not title:
                continue
            url = (
                content.get("canonicalUrl", {}).get("url")
                if isinstance(content.get("canonicalUrl"), dict)
                else None
            ) or content.get("link") or item.get("link") or ""
            pub_raw = content.get("pubDate") or item.get("providerPublishTime")
            published = None
            if isinstance(pub_raw, (int, float)):
                published = datetime.fromtimestamp(pub_raw, tz=timezone.utc)
            elif isinstance(pub_raw, str):
                try:
                    published = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                except ValueError:
                    published = None
            if published is None:
                published = datetime.now(timezone.utc)
            if published < window_start:
                continue
            summary = content.get("summary") or content.get("description") or ""
            item_obj = NewsItem(
                source=f"yahoo:{t}",
                title=title.strip(),
                url=url,
                published_at=published,
                summary=(summary or "")[:400],
                tickers=[t],        # pre-populated since we fetched per-ticker
            )
            out.append(item_obj)
    return out

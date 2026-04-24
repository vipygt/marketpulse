"""Bucket enriched NewsItems into digest sections."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Iterable

from models import NewsItem, MarketSnapshot, SectorSnapshot


@dataclass
class DigestBundle:
    """Everything the notifier needs, pre-grouped and sorted."""
    # Each ticker → news items mentioning it (most recent first)
    watchlist_hits: dict[str, list[NewsItem]] = field(default_factory=dict)
    # Sector key → SectorSnapshot (only 'hot' sectors)
    sector_heat: list[SectorSnapshot] = field(default_factory=list)
    # Tickers mentioned by ≥ N distinct sources, with their news items
    cross_source_tickers: list[tuple[str, list[str], list[NewsItem]]] = field(default_factory=list)
    # Macro / event keyword hits → items (dedup keeps first occurrence)
    macro_events: dict[str, list[NewsItem]] = field(default_factory=dict)
    # Counts for the header
    total_items: int = 0
    source_counts: dict[str, int] = field(default_factory=dict)


def _source_family(source: str) -> str:
    """rss:CNBC → rss, twitter:@DeItaone → twitter, yahoo:NVDA → yahoo.
    Used for "distinct sources" counting in cross-source resonance."""
    return source.split(":", 1)[0]


def aggregate(
    items: list[NewsItem],
    watchlist: Iterable[str],
    sectors_cfg: dict,
    snapshot: MarketSnapshot | None,
    *,
    sector_heat_threshold: int = 3,
    sector_etf_move_pct: float = 2.0,
    cross_source_threshold: int = 2,
    max_per_section: int = 8,
) -> DigestBundle:
    bundle = DigestBundle()
    bundle.total_items = len(items)

    # Source family counts for header
    for it in items:
        fam = _source_family(it.source)
        bundle.source_counts[fam] = bundle.source_counts.get(fam, 0) + 1

    # 1. Watchlist hits: any mention = include
    watch_set = {t.upper() for t in watchlist}
    by_ticker: dict[str, list[NewsItem]] = defaultdict(list)
    for it in items:
        for t in it.tickers:
            by_ticker[t].append(it)

    for t in watch_set:
        hits = by_ticker.get(t, [])
        if hits:
            # Most recent first, dedupe by title (same story often appears across sources)
            seen_titles: set[str] = set()
            deduped: list[NewsItem] = []
            for it in sorted(hits, key=lambda x: x.published_at, reverse=True):
                key = it.title.strip().lower()
                if key in seen_titles:
                    continue
                seen_titles.add(key)
                deduped.append(it)
            bundle.watchlist_hits[t] = deduped[:max_per_section]

    # 2. Sector heat
    etf_moves = (snapshot.sector_etfs if snapshot else {}) or {}
    for sec_key, sec_def in sectors_cfg.items():
        tickers = [t.upper() for t in (sec_def.get("tickers") or [])]
        hit_tickers = [t for t in tickers if by_ticker.get(t)]
        news_count = sum(len(by_ticker[t]) for t in hit_tickers)
        etf = sec_def.get("etf")
        etf_pct = etf_moves.get(etf) if etf else None

        heat = len(hit_tickers) >= sector_heat_threshold or (
            etf_pct is not None and abs(etf_pct) >= sector_etf_move_pct
        )
        if heat:
            bundle.sector_heat.append(SectorSnapshot(
                key=sec_key,
                name_cn=sec_def.get("name_cn") or sec_key,
                etf=etf,
                etf_change_pct=etf_pct,
                hit_tickers=hit_tickers,
                news_count=news_count,
            ))
    # Sort by: ETF move magnitude (if present), then hit count
    bundle.sector_heat.sort(
        key=lambda s: (-abs(s.etf_change_pct or 0), -len(s.hit_tickers), s.key)
    )

    # 3. Cross-source resonance: a ticker mentioned by ≥ N distinct source families
    # (Excludes watchlist since those are already surfaced separately.)
    cross: list[tuple[str, list[str], list[NewsItem]]] = []
    for t, its in by_ticker.items():
        if t in watch_set:
            continue
        fams = sorted({_source_family(i.source) for i in its})
        if len(fams) >= cross_source_threshold:
            # Most recent first; cap for display
            its_sorted = sorted(its, key=lambda x: x.published_at, reverse=True)[:max_per_section]
            cross.append((t, fams, its_sorted))
    # Ticker with most distinct source families first, then total mentions
    cross.sort(key=lambda row: (-len(row[1]), -len(row[2]), row[0]))
    bundle.cross_source_tickers = cross[:20]

    # 4. Macro events: group by first keyword hit so one story isn't listed 5x under Fed/CPI/rate/etc.
    macro_seen_urls: set[str] = set()
    for it in items:
        if not it.macro_hits:
            continue
        if it.url in macro_seen_urls:
            continue
        # Bucket under the *first* keyword that hit — gives tighter groupings than listing everywhere
        key = it.macro_hits[0]
        bundle.macro_events.setdefault(key, []).append(it)
        macro_seen_urls.add(it.url)
    # Cap each bucket and sort buckets by size
    for k in list(bundle.macro_events):
        bundle.macro_events[k] = sorted(
            bundle.macro_events[k], key=lambda x: x.published_at, reverse=True
        )[:max_per_section]
    bundle.macro_events = dict(
        sorted(bundle.macro_events.items(), key=lambda kv: -len(kv[1]))
    )

    return bundle

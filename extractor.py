"""Extract tickers, sector hits, and macro keyword hits from NewsItem text.

Ticker extraction rules (ordered by confidence):
  1. `$TICKER` cashtag    — definitive
  2. `(TICKER)` trailing  — "Nvidia (NVDA) rises…" — definitive
  3. Known company name   — "Nvidia" → NVDA, via alias table
  4. Bare uppercase token — only if the token is in our universe (watchlist + all sectors)
                            and NOT a common-English-word false positive

Rule 4 is the tricky one — "AI" is both a ticker (C3.ai) and the word "AI". We resolve by
requiring either a $ prefix, a (...) wrapper, or a non-ambiguous context. A ticker like "AI"
on its own will only match if `$AI` or `(AI)` or an alias like "C3.ai" appears.
"""
from __future__ import annotations

import re
from typing import Iterable

from models import NewsItem


# Cashtags: $NVDA, $nvda, $BRK.B
CASHTAG_RE = re.compile(r'(?<![A-Za-z0-9])\$([A-Za-z][A-Za-z0-9.]{0,9})(?![A-Za-z0-9])')
# "Foo (NVDA)" — 1-5 caps, optional .X, inside parens
PAREN_RE = re.compile(r'\(([A-Z]{1,5}(?:\.[A-Z])?)\)')
# "NYSE: NVDA" / "NASDAQ: NVDA"
EXCHANGE_RE = re.compile(r'\b(?:NYSE|NASDAQ|NYSEARCA|NYSEAMEX|AMEX|OTC)\s*:\s*([A-Z]{1,5})\b')


# Tickers that look like common English words — bare mention is too noisy.
# Only counted when wrapped in $ or (...) or reached via alias.
AMBIGUOUS_TICKERS = {
    "AI", "A", "ARE", "ALL", "ANY", "BE", "BY", "CAN", "DO", "FOR", "GO", "IT",
    "NEW", "NOW", "ON", "OR", "SO", "SEE", "THE", "TO", "UP", "US", "WE",
    "CEO", "CFO", "IPO", "EPS", "AUM", "ETF", "USD", "EU", "UK", "ID",
    "DD", "YOLO", "FOMO",  # reddit slang
    "MOD",   # 'moderator' false positive
    "NEXT",  # common word
}


# Company name / alias → ticker. Keep entries lowercase on LHS, tickers uppercase on RHS.
# Add more as you notice misses.
ALIASES: dict[str, str] = {
    # Watchlist
    "nvidia": "NVDA", "nvda": "NVDA",
    "apple": "AAPL",
    "microsoft": "MSFT",
    "tesla": "TSLA",
    "alphabet": "GOOG", "google": "GOOG",
    "amazon": "AMZN",
    "meta": "META", "facebook": "META",
    "intel": "INTC",
    "broadcom": "AVGO",
    "arm holdings": "ARM",
    "micron": "MU",
    "taiwan semiconductor": "TSM", "tsmc": "TSM",
    "asml": "ASML",
    "applied materials": "AMAT",
    "lam research": "LRCX",
    "kla": "KLAC",
    "marvell": "MRVL",
    "qualcomm": "QCOM",
    "texas instruments": "TXN",
    "advanced micro devices": "AMD",
    "unitedhealth": "UNH", "united health": "UNH",
    "sandisk": "SNDK",
    "oklo": "OKLO",
    # AI infra
    "palantir": "PLTR",
    "super micro": "SMCI", "supermicro": "SMCI",
    "dell": "DELL",
    "arista": "ANET",
    "vertiv": "VRT",
    "nebius": "NBIS",
    "coreweave": "CRWV",
    # AI software
    "c3.ai": "AI", "c3 ai": "AI",
    "salesforce": "CRM",
    "servicenow": "NOW",
    "snowflake": "SNOW",
    # Optical
    "ciena": "CIEN",
    "coherent": "COHR",
    "lumentum": "LITE",
    "applied optoelectronics": "AAOI",
    "infinera": "INFN",
    # Memory
    "western digital": "WDC",
    "seagate": "STX",
    # Energy oil
    "exxon": "XOM", "exxonmobil": "XOM",
    "chevron": "CVX",
    "conocophillips": "COP",
    "schlumberger": "SLB",
    "occidental": "OXY",
    # Energy power
    "vistra": "VST",
    "constellation energy": "CEG",
    "talen energy": "TLN",
    "nextera": "NEE",
    "bloom energy": "BE",
    "nuscale": "SMR",
    # Other common
    "berkshire": "BRK.B",
    "jpmorgan": "JPM", "jp morgan": "JPM",
    "goldman": "GS", "goldman sachs": "GS",
}


def build_universe(watchlist: Iterable[str], sectors: dict) -> tuple[set[str], dict[str, list[str]]]:
    """Return (all_known_tickers, ticker → [sector_key, ...]).
    Used both as the universe for bare-uppercase matching and to tag tickers with sectors."""
    universe: set[str] = set(watchlist)
    ticker_sectors: dict[str, list[str]] = {}
    for sec_key, sec_def in sectors.items():
        for t in sec_def.get("tickers") or []:
            universe.add(t)
            ticker_sectors.setdefault(t, []).append(sec_key)
    # Aliases' target tickers are also part of the universe
    for target in ALIASES.values():
        universe.add(target)
    return universe, ticker_sectors


def extract_tickers(text: str, universe: set[str]) -> list[str]:
    """Return distinct tickers mentioned in text. Order = first-seen."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def add(t: str) -> None:
        t = t.upper()
        if t in seen or t not in universe:
            return
        seen.add(t)
        found.append(t)

    # 1. Cashtags
    for m in CASHTAG_RE.finditer(text):
        add(m.group(1))

    # 2. Parenthesized
    for m in PAREN_RE.finditer(text):
        add(m.group(1))

    # 3. "NASDAQ: NVDA"
    for m in EXCHANGE_RE.finditer(text):
        add(m.group(1))

    # 4. Aliases. Scan lowercase text for each alias as a whole word.
    # Longer aliases first so "taiwan semiconductor" wins over "semi" (not an alias but illustrates).
    lower = text.lower()
    for alias in sorted(ALIASES, key=len, reverse=True):
        # Word boundaries for ASCII aliases; contains() for ones with punctuation like "c3.ai"
        if not alias.replace(" ", "").replace(".", "").isalnum():
            if alias in lower:
                add(ALIASES[alias])
            continue
        pattern = r'\b' + re.escape(alias) + r'\b'
        if re.search(pattern, lower):
            add(ALIASES[alias])

    # 5. Bare uppercase tokens (only if unambiguous and in universe)
    for m in re.finditer(r'\b([A-Z]{2,5})\b', text):
        tok = m.group(1)
        if tok in AMBIGUOUS_TICKERS:
            continue
        if tok in universe:
            add(tok)

    return found


def extract_macro_hits(text: str, keywords: list[str]) -> list[str]:
    """Return keywords found in text. Single-word keywords use word boundaries to avoid
    false positives ('SEC' matching 'second', 'Fed' matching 'Federal'). Multi-word
    keywords like 'rate cut' can use plain substring — the spaces act as boundaries."""
    if not text:
        return []
    hits: list[str] = []
    for kw in keywords:
        if " " in kw or "-" in kw:
            if kw.lower() in text.lower():
                hits.append(kw)
        else:
            if re.search(r'\b' + re.escape(kw) + r'\b', text, re.IGNORECASE):
                hits.append(kw)
    return hits


def enrich(
    items: list[NewsItem],
    universe: set[str],
    ticker_sectors: dict[str, list[str]],
    macro_keywords: list[str],
) -> list[NewsItem]:
    """Mutates items in-place: fills .tickers, .sectors, .macro_hits. Returns same list for chaining."""
    for it in items:
        # News from per-ticker fetches (yahoo:NVDA, finnhub:co:NVDA) arrive with tickers pre-set;
        # still run extraction to pick up any co-mentioned names in the title.
        text_blob = f"{it.title} {it.summary}"
        extracted = extract_tickers(text_blob, universe)
        merged: list[str] = []
        seen: set[str] = set()
        for t in list(it.tickers) + extracted:
            if t not in seen:
                seen.add(t)
                merged.append(t)
        it.tickers = merged

        sec_set: list[str] = []
        for t in it.tickers:
            for s in ticker_sectors.get(t, []):
                if s not in sec_set:
                    sec_set.append(s)
        it.sectors = sec_set

        it.macro_hits = extract_macro_hits(text_blob, macro_keywords)

    return items

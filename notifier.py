"""Format the digest and send to Telegram. Chunks long digests into multiple messages."""
from __future__ import annotations

import html
import time
from datetime import datetime
from typing import Iterable

import requests

from aggregator import DigestBundle
from models import MarketSnapshot, NewsItem


TG_MAX = 4000
MAX_ATTEMPTS = 3
TIMEOUT = 60


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str, dry_run: bool = False):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.api = f"https://api.telegram.org/bot{bot_token}"
        self.dry_run = dry_run

    def _send(self, text: str) -> None:
        if self.dry_run:
            print("─" * 60)
            print(text)
            print("─" * 60)
            return

        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        last_err: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                resp = requests.post(
                    f"{self.api}/sendMessage",
                    json=payload,
                    timeout=TIMEOUT,
                )
                if resp.status_code == 429 or resp.status_code >= 500:
                    print(f"  ! telegram HTTP {resp.status_code} (attempt {attempt + 1}/{MAX_ATTEMPTS})")
                    if attempt < MAX_ATTEMPTS - 1:
                        time.sleep(2 ** attempt)
                        continue
                if not resp.ok:
                    print(f"  ! telegram error: {resp.status_code} {resp.text}")
                resp.raise_for_status()
                time.sleep(0.4)
                return
            except requests.RequestException as e:
                last_err = e
                print(f"  ! telegram send failed (attempt {attempt + 1}/{MAX_ATTEMPTS}): {e}")
                if attempt < MAX_ATTEMPTS - 1:
                    time.sleep(2 ** attempt)
        raise RuntimeError(f"telegram send failed after {MAX_ATTEMPTS} attempts: {last_err}")

    def send_digest(
        self,
        bundle: DigestBundle,
        snapshot: MarketSnapshot | None,
        watchlist_meta: dict[str, str],
        sectors_cfg: dict,
        window_start: datetime,
        window_end: datetime,
        show_top_movers: bool = True,
        show_sector_etfs: bool = True,
    ) -> None:
        # Build one long rendered string, then chunk to TG_MAX-sized sends.
        sections: list[str] = []

        # --- Header ----------------------------------------------------
        src_parts = " · ".join(
            f"{fam} {n}" for fam, n in sorted(bundle.source_counts.items(), key=lambda kv: -kv[1])
        )
        header = (
            f"🇺🇸 <b>美股每日情报</b>\n"
            f"<i>{window_start:%Y-%m-%d %H:%M} → {window_end:%Y-%m-%d %H:%M}</i>\n"
            f"共 <b>{bundle.total_items}</b> 条 · {src_parts}"
        )

        # --- Market snapshot -------------------------------------------
        if snapshot and show_top_movers and snapshot.indices:
            idx_line = " · ".join(
                f"{name} <b>{_pct(pct)}</b>" for name, pct in snapshot.indices.items()
            )
            sections.append(f"\n📊 <b>市场回顾</b>\n{idx_line}")

        if snapshot and show_sector_etfs and snapshot.sector_etfs:
            etf_line = " · ".join(
                f"{etf} <b>{_pct(pct)}</b>" for etf, pct in snapshot.sector_etfs.items()
            )
            sections.append(f"板块ETF: {etf_line}")

        # --- Sector heat -----------------------------------------------
        if bundle.sector_heat:
            sections.append("\n🔥 <b>板块异动</b>")
            for s in bundle.sector_heat:
                line = f"\n<b>{s.name_cn}</b>"
                if s.etf and s.etf_change_pct is not None:
                    line += f" · {s.etf} {_pct(s.etf_change_pct)}"
                line += f" · {len(s.hit_tickers)} 只票命中 / {s.news_count} 条新闻"
                if s.hit_tickers:
                    line += f"\n  涉及: {', '.join(s.hit_tickers[:12])}"
                sections.append(line)

        # --- Watchlist hits --------------------------------------------
        if bundle.watchlist_hits:
            sections.append("\n\n⭐ <b>自选股动态</b>")
            # Preserve config order if provided via watchlist_meta dict ordering
            order = list(watchlist_meta.keys())
            for t in order:
                items = bundle.watchlist_hits.get(t)
                if not items:
                    continue
                name_cn = watchlist_meta.get(t, "")
                quote_hint = ""
                if snapshot:
                    q = next((m for m in snapshot.watchlist_quotes if m.ticker == t), None)
                    if q:
                        quote_hint = f" · 今日 {_pct(q.change_pct)}"
                sections.append(
                    f"\n📌 <b>{t}</b> {html.escape(name_cn)}{quote_hint} · {len(items)} 条"
                )
                for it in items:
                    sections.append(_format_news_item(it, indent=True))

        # --- Cross-source tickers --------------------------------------
        if bundle.cross_source_tickers:
            sections.append("\n\n🌐 <b>跨源热点</b> <i>(多个独立来源都提到)</i>")
            for t, fams, its in bundle.cross_source_tickers:
                sections.append(
                    f"\n<b>{t}</b> · {len(fams)} 个来源 ({', '.join(fams)}) · {len(its)} 条"
                )
                for it in its[:3]:  # keep it tight; watchlist is the main event
                    sections.append(_format_news_item(it, indent=True))

        # --- Macro events ----------------------------------------------
        if bundle.macro_events:
            sections.append("\n\n⚠️ <b>宏观/事件</b>")
            for kw, its in bundle.macro_events.items():
                sections.append(f"\n<b>📎 {html.escape(kw)}</b> · {len(its)} 条")
                for it in its:
                    sections.append(_format_news_item(it, indent=True))

        # --- Watchlist quote table (footer) ----------------------------
        if snapshot and snapshot.watchlist_quotes:
            sections.append("\n\n📈 <b>自选今日涨跌</b>")
            rows = sorted(snapshot.watchlist_quotes, key=lambda m: m.change_pct, reverse=True)
            for q in rows:
                name = watchlist_meta.get(q.ticker, q.name or "")
                sections.append(
                    f"  {_pct(q.change_pct):>7}  <b>{q.ticker:<5}</b>  {html.escape(name)}"
                )

        if not any([bundle.watchlist_hits, bundle.sector_heat, bundle.cross_source_tickers, bundle.macro_events]):
            sections.append("\n\n📭 过去 24h 未命中有效信号")

        self._send_chunked(header, sections)

    def _send_chunked(self, header: str, sections: list[str]) -> None:
        buf = header
        for section in sections:
            if len(section) > TG_MAX:
                section = section[: TG_MAX - 16] + "\n…(已截断)"
            piece = "\n" + section if not section.startswith("\n") else section
            if len(buf) + len(piece) > TG_MAX:
                self._send(buf)
                buf = section.lstrip("\n")
            else:
                buf += piece
        if buf.strip():
            self._send(buf)


def _pct(v: float) -> str:
    """Format a percent like +2.3% / -0.5%. Returns plain string; caller wraps in <b> if desired."""
    sign = "+" if v > 0 else ""
    return f"{sign}{v:.2f}%"


def _format_news_item(it: NewsItem, indent: bool = False) -> str:
    """One bullet line with source tag, clickable English title, and a Chinese takeaway
    (preferred) or English excerpt (fallback)."""
    prefix = "  • " if indent else "• "
    src_tag = _short_source(it.source)
    title = html.escape(it.title)
    url = it.url or "#"
    # Title-as-link is Telegram-friendly: one tap opens the story.
    line = f'{prefix}<b>[{html.escape(src_tag)}]</b> <a href="{html.escape(url)}">{title}</a>'

    # Prefer Gemini-generated Chinese takeaway when available — it's denser than the raw feed excerpt
    if it.summary_cn:
        line += f"\n    💡 {html.escape(it.summary_cn)}"
    else:
        summary = (it.summary or "").strip()
        if summary and summary.lower() != it.title.lower():
            snippet = summary[:160]
            if len(summary) > 160:
                snippet += "…"
            line += f"\n    <i>{html.escape(snippet)}</i>"
    return line


def _short_source(source: str) -> str:
    """rss:CNBC Top News → CNBC; twitter:@DeItaone → @DeItaone; yahoo:NVDA → Yahoo."""
    if source.startswith("rss:"):
        # Drop "(titles only)" etc. noise from config names
        name = source[4:].split(" (")[0]
        # Strip trailing descriptors
        return name.replace(" TopStories", "").replace(" MarketPulse", "")
    if source.startswith("twitter:"):
        return source[8:]
    if source.startswith("reddit:"):
        return f"r/{source[7:]}"
    if source.startswith("yahoo:"):
        return "Yahoo"
    if source.startswith("finnhub:"):
        return "Finnhub"
    return source

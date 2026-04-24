"""Batch-summarize English news into 1-line Chinese takeaways via Gemini 2.5 Flash.

Design notes:
- One batched request per run (not per-item). Gemini's 1M context makes this trivially cheap.
- Only items actually shown in the digest are summarized — caller collects them.
- Structured JSON output (response_schema) — Gemini enforces the schema server-side, so
  we don't need to defensively parse free-form text.
- Graceful degrade: any failure → skip silently, notifier falls back to English excerpt.
- Retries on 503/429 (free tier is often throttled during peak hours).
"""
from __future__ import annotations

import os
import time
from typing import Iterable

from models import NewsItem


MAX_ATTEMPTS = 3
# Free-tier Gemini 503s a lot during peak hours; backoff aggressively
RETRY_DELAYS = [2, 6, 15]


SYSTEM_PROMPT = """你是一个美股新闻编辑，帮一个中国 trader 每天快速过新闻。
给你一批英文财经新闻（标题 + 摘要），为每条写 **一句** 中文要点（每条 25-50 字）。

要抓住：
1. 涉及的公司（带 ticker）或板块
2. 关键数字/催化剂（涨跌幅、财报数字、deal 金额、分析师目标价等）
3. 方向（利好/利空/中性）

**不是逐字翻译**，是把新闻核心信息压缩成一行。保留关键英文术语和 ticker（NVDA, EPS, Q1 这种）。

例子：
英文: "Intel shares jump 20% as it predicts revenue surge from AI data centres"
中文: "Intel 股价 +20%，CEO 指引 AI 数据中心需求强劲，Q1 财报大超预期"

英文: "China has added seven European entities to its export control list"
中文: "中方将 7 家欧盟实体列入出口管制，涉及军工领域"

英文: "DOJ arrests U.S. soldier for $400K winning Polymarket bets on Maduro capture"
中文: "DOJ 逮捕一名美军士兵，利用 Maduro 抓捕内幕信息在 Polymarket 获利 $400K"
"""


def _build_user_prompt(items: list[NewsItem]) -> str:
    """Pack all items into one prompt as a numbered list."""
    lines = ["请为以下 {n} 条新闻分别生成 1 句中文要点。".format(n=len(items))]
    for i, it in enumerate(items):
        # Strip twitter t.co noise to save tokens and avoid confusing the model
        text = it.title
        if it.summary and it.summary.lower() != it.title.lower():
            text = f"{it.title}. {it.summary}"
        # Trim overly long tweets
        text = text[:800]
        lines.append(f"\n[{i}] {text}")
    return "\n".join(lines)


def summarize(
    items: list[NewsItem],
    model: str = "gemini-2.5-flash",
    api_key: str | None = None,
    max_batch: int = 60,
) -> None:
    """Fill .summary_cn on each item. Mutates in place. No-op if no key or empty list."""
    if not items:
        return

    api_key = api_key or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("  · summarizer    (skipped — no GOOGLE_API_KEY)")
        return

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        print("  ! summarizer: google-genai not installed — run: pip install google-genai")
        return

    # Schema forces the model to return exactly {id: int, summary: str} objects.
    # Without this Gemini sometimes wraps output in markdown fences or extra prose.
    response_schema = {
        "type": "ARRAY",
        "items": {
            "type": "OBJECT",
            "properties": {
                "id": {"type": "INTEGER"},
                "summary": {"type": "STRING"},
            },
            "required": ["id", "summary"],
        },
    }

    client = genai.Client(api_key=api_key)

    # Process in batches — 60 items per call is safe, well under rate limits and
    # keeps any single failure from nuking the whole digest.
    for start in range(0, len(items), max_batch):
        batch = items[start : start + max_batch]
        prompt = _build_user_prompt(batch)
        resp = None
        last_err: Exception | None = None
        for attempt in range(MAX_ATTEMPTS):
            try:
                resp = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0.3,   # slight variation is fine; we want concise, not creative
                    ),
                )
                break
            except Exception as e:
                last_err = e
                msg = str(e)
                # 503 (overloaded) and 429 (rate-limited) are retryable; anything else isn't.
                retryable = "503" in msg or "429" in msg or "UNAVAILABLE" in msg or "RESOURCE_EXHAUSTED" in msg
                if not retryable or attempt == MAX_ATTEMPTS - 1:
                    break
                print(f"  · summarizer batch {start}: retryable error (attempt {attempt + 1}/{MAX_ATTEMPTS}), backing off {RETRY_DELAYS[attempt]}s")
                time.sleep(RETRY_DELAYS[attempt])
        if resp is None:
            print(f"  ! summarizer batch {start} failed: {last_err}")
            continue

        # SDK parses JSON when response_schema is set; `parsed` is a list of dicts
        parsed = getattr(resp, "parsed", None)
        if not parsed:
            # Fallback: try to load from .text
            import json
            try:
                parsed = json.loads(resp.text)
            except Exception as e:
                print(f"  ! summarizer batch {start}: could not parse response ({e})")
                continue

        applied = 0
        for entry in parsed:
            try:
                idx = int(entry["id"])
                summary = (entry.get("summary") or "").strip()
            except (KeyError, ValueError, TypeError):
                continue
            if 0 <= idx < len(batch) and summary:
                batch[idx].summary_cn = summary
                applied += 1
        print(f"  · summarizer    {applied}/{len(batch)} summarized (batch {start // max_batch + 1})")


def collect_items_to_summarize(bundle) -> list[NewsItem]:
    """Walk the DigestBundle and return the unique NewsItems that will actually be shown.
    We skip items only referenced in 📈 自选今日涨跌 (no news, just price) and 📊 市场回顾."""
    seen_ids: set[int] = set()
    out: list[NewsItem] = []

    def add_all(it_list: Iterable[NewsItem]) -> None:
        for it in it_list:
            if id(it) in seen_ids:
                continue
            seen_ids.add(id(it))
            out.append(it)

    for items in bundle.watchlist_hits.values():
        add_all(items)
    for _t, _fams, items in bundle.cross_source_tickers:
        add_all(items)
    for items in bundle.macro_events.values():
        add_all(items)

    return out

# MarketPulse — 美股每日情报推送

每天抓取 RSS + Yahoo + Twitter + 可选 Finnhub 的美股相关新闻，识别 watchlist 命中、板块异动、跨源热点、宏观事件，按中文段落 + 英文原标题的格式推到 Telegram。

目标用户：在国内盯美股的 trader，每天早上（北京 08:00）看一眼过去 24h 发生了什么，不用刷 10 个网站。

## 核心设计

**能用 RSS/API 就不爬页面** —— 爬 Bloomberg / WSJ / FT 就是跟 Cloudflare 死磕，没意义。所以：

| 策略 | 来源 | 覆盖 |
|---|---|---|
| RSS | CNBC, MarketWatch, Yahoo, FT, Seeking Alpha, Benzinga, Investing.com | 主流财经头条 |
| Yahoo Finance API (`yfinance`) | 指数 / 板块 ETF / 自选涨跌 / 个股新闻 | 行情和公司新闻 |
| TwitterAPI.io（复用 koltracker 的 key） | @DeItaone, @unusual_whales, @zerohedge, @FirstSquawk, @CNBCnow, @Reuters, @WSJmarkets, @business | 突发快讯（比 RSS 快 5-15 分钟） |
| Finnhub（可选） | 市场新闻 + 每只自选股公司新闻 | 补漏 |
| Reddit | 默认禁用（2024 后匿名 JSON 全 403） | — |

付费墙站点（WSJ/FT/Barron's）只拿标题和链接，不尝试绕墙。

## 四个推送 section

1. **📊 市场回顾** —— S&P 500 / Nasdaq / Dow / VIX + 板块 ETF 涨跌
2. **🔥 板块异动** —— 某板块 ≥3 只票命中新闻，或板块 ETF 单日 >2% 异动
3. **⭐ 自选股动态** —— watchlist 任一成员被任何来源提到就列出
4. **🌐 跨源热点** —— 某非自选 ticker 被 ≥2 个独立来源提到（比如同一支票 RSS + Twitter 都在说）
5. **⚠️ 宏观/事件** —— Fed / CPI / tariff / halt / acquires / SEC / DOJ 等关键词命中
6. **📈 自选今日涨跌** —— watchlist 全员当日涨跌排序

每条新闻显示：**英文原标题**（可点击）+ **💡 中文要点**（Gemini 2.5 Flash-Lite 自动生成，抓核心信息，不是逐字翻译）。

## Setup

```bash
# 1. 依赖
pip install -r requirements.txt

# 2. 环境变量 —— 可以直接复用 koltracker 的同一个 bot
cp .env.example .env
# 或者直接从 koltracker 拷过来（同一个 bot + chat_id 推两个频道也行）
cp ../koltracker/.env .env
# 编辑 .env 填入 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, (可选) TWITTERAPI_IO_KEY, FINNHUB_KEY
```

## 跑起来

```bash
# 本地测试 —— 不发 Telegram，摘要打印到终端
python tracker.py --dry-run

# 只测某个源（调试用）
python tracker.py --dry-run --only=rss
python tracker.py --dry-run --only=twitter,yfinance

# 正式跑一次（发 Telegram）
python tracker.py
```

## 定时（macOS launchd，每天北京 08:00）

新建 `~/Library/LaunchAgents/com.user.marketpulse.plist`：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.user.marketpulse</string>

    <key>ProgramArguments</key>
    <array>
        <string>/opt/homebrew/bin/python3</string>
        <string>/Users/ai/cc/marketpulse/tracker.py</string>
    </array>

    <key>WorkingDirectory</key>
    <string>/Users/ai/cc/marketpulse</string>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key><integer>8</integer>
        <key>Minute</key><integer>0</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>/Users/ai/cc/marketpulse/run.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/ai/cc/marketpulse/run.log</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
</dict>
</plist>
```

然后加载：

```bash
launchctl load  ~/Library/LaunchAgents/com.user.marketpulse.plist
# 想立刻跑一次验证：
launchctl start com.user.marketpulse
# 停掉：
launchctl unload ~/Library/LaunchAgents/com.user.marketpulse.plist
```

注意 macOS 睡眠时 launchd 不会触发；如果电脑经常合盖，考虑用 GitHub Actions 定时跑（见下）。

### 替代：GitHub Actions

在仓库 `.github/workflows/daily.yml`：

```yaml
name: marketpulse-daily
on:
  schedule:
    - cron: '0 0 * * *'   # UTC 00:00 = 北京 08:00
  workflow_dispatch:
jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: '3.11' }
      - run: pip install -r requirements.txt
      - run: python tracker.py
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
          TWITTERAPI_IO_KEY: ${{ secrets.TWITTERAPI_IO_KEY }}
          FINNHUB_KEY: ${{ secrets.FINNHUB_KEY }}
```

## 配置要点（`config.yaml`）

```yaml
lookback_hours: 24             # 每次回看的时间窗口

watchlist:                     # 自选股，任何来源提到就推
  ARM: "Arm 控股"
  INTC: "英特尔"
  ...

sectors:                       # 板块定义（同一 ticker 可多板块）
  semiconductor:
    etf: SMH                   # 用来算板块 ETF 异动
    tickers: [NVDA, AMD, ...]

sector_heat_threshold: 3       # 某板块 ≥N 只票命中才算"板块异动"
sector_etf_move_pct: 2.0       # 或板块 ETF 单日涨跌 ≥N% 也算
cross_source_threshold: 2      # 跨源共振阈值

macro_keywords_en: [...]       # 命中的关键词会进"宏观/事件"段
```

想加自己关注的 Twitter 账号：在 `sources.twitter.accounts` 追加即可。
想加公司别名（比如 "英伟达" → NVDA 的映射）：改 `extractor.py` 里的 `ALIASES` 字典。

## 成本

- RSS / Yahoo / Reddit: **$0**
- Finnhub 免费版（可选）: 60 req/min，每天 ~50 次调用，**$0**
- TwitterAPI.io: ~8 账号 × 40 条 × $0.00015 = **$0.05/天**
- Gemini 2.5 Flash-Lite（中文要点）: 一次批量调用 1000 tokens ≈ **$0**（免费额度 1000 req/day 用不到 1%）

一个月约 **$1.5**，全部跑下来一杯咖啡都不到。

## 中文要点（Gemini 集成）

每条推送的新闻下面会有一行 💡 中文要点，由 Gemini 2.5 Flash-Lite 生成。

**获取 API key**（免费）：
1. 访问 [ai.google.dev](https://ai.google.dev)
2. 点 "Get API key" → 用 Google 账号登录 → 创建 key
3. 把 key 存进 `.env`: `GOOGLE_API_KEY=AIzaSy...`

**不想用的话**：`config.yaml` 里 `summarize.enabled: false`，或命令行加 `--no-summarize`，或者直接不填 `GOOGLE_API_KEY`（代码自动跳过）。

**模型选择**：默认 `gemini-2.5-flash-lite`，免费额度大、响应快、中文质量足够。想要更好质量可以改成 `gemini-2.5-flash`（但高峰时段经常 503，有重试但偶尔还是会失败 fallback 回英文摘要）。

## 已知限制

1. **yfinance 的自选涨跌在盘前/盘后可能失真** —— `fast_info` 返回的 `lastPrice`/`previousClose` 在美股收盘 + 盘后交易期间偶尔会给出反向百分比（比如 INTC 盘后 +20% 显示成 -16%）。新闻部分不受影响，只影响最底部"自选今日涨跌"表。如果很影响使用，改成用 `yfinance.download(period='2d')` 自己算最近两个收盘价之差更可靠。
2. **Reddit 默认禁用** —— 2024 起 Reddit 对 `*.reddit.com/*.json` 的匿名请求全部 403。想启用要注册 Reddit app（reddit.com/prefs/apps → "script" 类型）+ 改 `fetchers/reddit.py` 走 OAuth2。考虑到 Twitter 源已经覆盖了 r/wallstreetbets 转载的大部分新闻，不强求。
3. **新闻标题保留英文** —— 没加 LLM 翻译步骤，因为：(a) 增加延迟和成本，(b) 英文原标题其实更有信息量（翻译会丢掉语气和专有名词）。如果想要中文摘要，可以加一个可选的 `--summarize` 步骤调 Haiku API（~$0.02/天）—— 目前没做。

## 项目结构

```
marketpulse/
├── config.yaml              # 源、watchlist、板块、关键词、阈值
├── tracker.py               # main 入口，支持 --dry-run / --only
├── models.py                # NewsItem / MarketSnapshot dataclass
├── extractor.py             # ticker 抽取 + 板块匹配 + 关键词命中
├── aggregator.py            # 跨源共振 + 板块热度 + 自选股命中
├── notifier.py              # Telegram 推送（抄 koltracker 的 chunking）
├── fetchers/
│   ├── rss.py               # feedparser 多源并发
│   ├── yfinance_movers.py   # 指数 / ETF / 自选 / per-ticker 新闻
│   ├── reddit.py            # 默认禁用
│   ├── finnhub.py           # 可选，需 FINNHUB_KEY
│   └── twitter.py           # 复用 koltracker 的 TwitterAPIClient
└── requirements.txt
```

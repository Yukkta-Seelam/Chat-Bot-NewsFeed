# News Chatbot

A terminal chatbot that answers questions about current news using the Claude API. It combines two data sources: an RSS cache for what's happening right now, and a historical search tool for anything older or off the curated list.

**RSS sources (current news, cached locally):** TechCrunch, Hacker News, BBC, The New York Times, The Guardian, NPR, Al Jazeera.

**Historical search:** NewsAPI.org (last ~30 days, needs a free API key) with automatic fallback to GDELT (no key needed, years of history).

## How it works

```
You ──▶ chatbot.py ──▶ Claude API
              │             │  tool calls
              ▼             ▼
        news_store.py ◀── fetch_latest(source, limit)
              │           search_articles(query)
              ▼
        articles.db (SQLite + FTS5) ◀── RSS feeds (tech + world news)

        news_api.py    ◀── search_historical_news(query, days_back, limit)
              │
              ▼
        NewsAPI.org (≤30 days, needs key) → falls back to → GDELT (no key, deep history)
```

- **`news_store.py`** fetches the RSS feeds with `feedparser` and caches articles in `articles.db`. Feeds are re-fetched at most once every 10 minutes; everything else is served from the cache. Search uses SQLite FTS5 full-text search over titles and summaries. This only ever holds roughly the last day of each feed — RSS doesn't expose history.
- **`news_api.py`** handles anything the RSS cache can't: date-scoped or historical search. It tries NewsAPI.org first (clean, source-attributed results, but its free tier only covers the last ~30 days and needs an API key), and falls back to GDELT (no key required, covers years of history, results are noisier with no summaries).
- **`chatbot.py`** runs the conversation loop and decides, via Claude, which of the three tools to call. Model is `claude-opus-4-8`, responses stream to your terminal.

## Setup

Requires Python 3.10+.

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...   # required — from https://platform.claude.com
export NEWSAPI_KEY=...                # optional — from https://newsapi.org/register (free)
```

`NEWSAPI_KEY` is optional. Without it, historical searches within the free tier's ~30-day window are just handled by GDELT instead — no functionality is lost, NewsAPI just gives cleaner metadata when available.

## Run

```bash
python chatbot.py
```

Example questions:

- "What are today's top stories?"
- "What's the latest on Hacker News?"
- "Give me the top 5 BBC headlines."
- "What happened with the government shutdown last week?"
- "Any news about OpenAI from last month?"

Type `quit` (or Ctrl-C) to exit.

## Notes

- `articles.db` is created automatically in the project directory on first run. Delete it to reset the RSS cache.
- The RSS cache only contains what each feed currently exposes (roughly the latest 20-30 items per source), and grows over time as the bot keeps running.
- RSS sources are defined in the `FEEDS` dict in `news_store.py` — add another `name: rss_url` entry there to include a new feed.
- GDELT's public API is rate-limited to about one request every 5 seconds; `news_api.py` throttles automatically to respect that.

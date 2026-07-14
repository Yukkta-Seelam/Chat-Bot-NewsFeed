# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Python CLI chatbot that answers questions about current news. Claude (via the Anthropic API) is given three tools: `fetch_latest` and `search_articles` query a local SQLite cache of RSS articles from seven sources (TechCrunch, Hacker News, BBC, NYT, The Guardian, NPR, Al Jazeera); `search_historical_news` covers anything older than the RSS cache's ~1-day window, via NewsAPI.org with a GDELT fallback.

## Commands

```bash
pip3 install -r requirements.txt        # anthropic + feedparser + requests
export ANTHROPIC_API_KEY=sk-ant-...     # required to chat
export NEWSAPI_KEY=...                  # optional — historical search works via GDELT without it
python3 chatbot.py                      # run the bot
```

Test the data layers without spending API tokens:

```bash
python3 -c "import news_store; c = news_store.get_db(); print(news_store.fetch_latest(c, 'all', 5))"
python3 -c "import news_store; c = news_store.get_db(); print(news_store.search_articles(c, 'AI'))"
python3 -c "import news_api; print(news_api.search_historical_news('AI', days_back=14))"
```

There is no test suite, linter, or build step.

## Architecture

Three modules with a strict split:

- **`news_store.py`** — RSS/cache concerns. Fetches RSS via `feedparser` into `articles.db` (SQLite). Search is FTS5 (`articles_fts` virtual table kept in sync by triggers — do not write to it directly). Feed refreshes are throttled to once per 10 minutes per source via the module-level `_last_refresh` dict; both tool functions call `refresh_source()` themselves, so callers never refresh explicitly. Only ever holds roughly the last day of each feed — RSS doesn't expose history.
- **`news_api.py`** — external historical-search concerns. `search_historical_news(query, days_back, limit)` is the single entry point; it routes internally to `_search_newsapi()` when `NEWSAPI_KEY` is set and `days_back <= 30` (NewsAPI's free-tier window), falling back to `_search_gdelt()` (no key needed) otherwise or on any NewsAPI failure. GDELT is throttled to one request per 5 seconds via `_wait_for_gdelt_rate_limit()` (module-level `_last_gdelt_request` timestamp) — GDELT's public API enforces this and returns 429 if violated; don't remove the throttle or tighten the interval.
- **`chatbot.py`** — all API/orchestration concerns. Manual agentic loop (not the beta tool runner): stream response → if `stop_reason == "tool_use"`, execute tools, append all `tool_result` blocks in a single user message, re-request. Full conversation history lives in `messages`; on API errors the turn is rolled back to `checkpoint` so history never contains a dangling `tool_use` without its `tool_result`.

Conventions that must hold when editing:

- **All three tool functions return JSON strings** (`news_store.fetch_latest`, `news_store.search_articles`, `news_api.search_historical_news`) — they are Claude tool results, not Python objects. Errors go in the JSON body (`{"error": ...}`) rather than being raised, so a bad call surfaces to the model instead of crashing the loop.
- **RSS sources are defined once**, in `news_store.FEEDS`. The `fetch_latest` tool schema enum, system prompt, and startup banner in `chatbot.py` all derive from it — adding an RSS source is a one-line change to `FEEDS` only.
- `fetch_latest("all", ...)` interleaves sources round-robin (one article per source per rank) so high-volume feeds don't drown out low-volume ones. Don't replace this with a plain `ORDER BY published DESC`.
- FTS5 queries wrap each user term in double quotes before `MATCH` so punctuation/operators in user input can't break the query. Keep that sanitization if touching search.
- `news_api._search_newsapi()` returns `None` (not an exception, not a JSON error) on any failure — missing key, bad key (401), free-tier range exceeded (426), rate limited (429) — specifically so `search_historical_news()` can fall through to GDELT silently. Don't change it to raise or return an error JSON, or the fallback breaks.
- `news_api._search_gdelt()` retries once on a 429 with an extra `GDELT_RETRY_BACKOFF_SECONDS` (8s) backoff before giving up — GDELT's public API rate-limits aggressively on shared/anonymous IPs even when the 5s spacing throttle is respected. Only retries on 429, not on other failures.
- Model is `claude-opus-4-8` with `thinking={"type": "adaptive"}` and streaming. A missing Anthropic API key surfaces as a plain `TypeError` from the SDK at request time (not `AuthenticationError`) — `main()` has a dedicated handler for it.

## Gotchas

- `articles.db` is generated state — safe to delete to reset the cache; never commit it.
- This directory is not its own git repo (it sits inside a repo rooted at the home directory). There is no `.gitignore` here; if one is added, it should cover `articles.db` and `__pycache__/`.
- GDELT's public API can return 429 even when the local 5-second throttle is respected, if the environment's egress IP is shared with other rate-limited traffic (observed during development in a sandboxed environment). This is expected and handled gracefully — `_search_gdelt()` returns a JSON `{"error": ...}` rather than crashing.

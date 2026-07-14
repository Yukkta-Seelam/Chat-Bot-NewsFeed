"""Query NewsAPI.org and GDELT for date-scoped / historical news search.

Complements news_store.py: the RSS cache only holds each feed's current
"latest" window (roughly the last day), so anything older or more specific
needs a real search API. NewsAPI.org gives clean, source-attributed results
but its free tier only covers the last ~30 days. GDELT needs no API key and
covers years of history, at the cost of noisier results with no summaries.

search_historical_news() is the single entry point chatbot.py calls; it
routes between the two providers so the model only has one tool to reason
about.
"""

import json
import os
import time
from datetime import date, timedelta

import requests

NEWSAPI_URL = "https://newsapi.org/v2/everything"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

REQUEST_TIMEOUT = 15

# GDELT's public API asks for at most one request every 5 seconds, and can
# still 429 occasionally even when that's respected (shared/anonymous IPs
# see stricter enforcement). One retry with extra backoff smooths over the
# transient case without the caller (or Claude) having to retry itself.
GDELT_MIN_INTERVAL_SECONDS = 5
GDELT_MAX_ATTEMPTS = 2
GDELT_RETRY_BACKOFF_SECONDS = 8
_last_gdelt_request: float | None = None


def _wait_for_gdelt_rate_limit() -> None:
    global _last_gdelt_request
    if _last_gdelt_request is not None:
        elapsed = time.monotonic() - _last_gdelt_request
        if elapsed < GDELT_MIN_INTERVAL_SECONDS:
            time.sleep(GDELT_MIN_INTERVAL_SECONDS - elapsed)
    _last_gdelt_request = time.monotonic()


def _format(articles: list) -> str:
    if not articles:
        return json.dumps({"articles": [], "note": "No matching articles found."})
    return json.dumps({"articles": articles})


def _gdelt_error(exc) -> str:
    hint = ""
    if not os.environ.get("NEWSAPI_KEY"):
        hint = (
            " No NEWSAPI_KEY is configured, so this query had no fallback — GDELT is the only "
            "provider available. Tell the user that setting NEWSAPI_KEY (free at "
            "newsapi.org/register) would let searches within the last 30 days skip GDELT "
            "entirely and avoid this. Do not suggest retrying later; this rate limit has been "
            "observed to persist for extended periods."
        )
    return json.dumps({"error": f"GDELT request failed: {exc}.{hint}"})


def _search_newsapi(query: str, days_back: int, limit: int) -> str | None:
    """Returns a JSON string on success, or None if unavailable/failed (caller falls back to GDELT)."""
    api_key = os.environ.get("NEWSAPI_KEY")
    if not api_key:
        return None

    from_date = (date.today() - timedelta(days=days_back)).isoformat()
    try:
        resp = requests.get(
            NEWSAPI_URL,
            params={
                "q": query,
                "from": from_date,
                "sortBy": "publishedAt",
                "language": "en",
                "pageSize": limit,
            },
            headers={"X-Api-Key": api_key},
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code != 200:
            # 401 bad key, 426 range too old for the free tier, 429 rate limited, etc.
            return None
        data = resp.json()
    except (requests.RequestException, ValueError):
        return None

    articles = [
        {
            "source": (a.get("source") or {}).get("name") or "NewsAPI",
            "title": a.get("title") or "",
            "link": a.get("url") or "",
            "summary": (a.get("description") or "")[:500],
            "published": a.get("publishedAt"),
        }
        for a in data.get("articles", [])
        if a.get("title") and a.get("url")
    ]
    return _format(articles)


def _search_gdelt(query: str, days_back: int, limit: int) -> str:
    start = (date.today() - timedelta(days=days_back)).strftime("%Y%m%d000000")
    data = None
    last_error: Exception | None = None

    for attempt in range(GDELT_MAX_ATTEMPTS):
        _wait_for_gdelt_rate_limit()
        try:
            resp = requests.get(
                GDELT_URL,
                params={
                    "query": query,
                    "mode": "ArtList",
                    "format": "json",
                    "maxrecords": limit,
                    "startdatetime": start,
                    "sort": "DateDesc",
                },
                timeout=REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            data = resp.json()
            break
        except requests.HTTPError as exc:
            last_error = exc
            is_rate_limited = exc.response is not None and exc.response.status_code == 429
            if is_rate_limited and attempt + 1 < GDELT_MAX_ATTEMPTS:
                time.sleep(GDELT_RETRY_BACKOFF_SECONDS)
                continue
            return _gdelt_error(exc)
        except (requests.RequestException, ValueError) as exc:
            return _gdelt_error(exc)

    if data is None:
        return _gdelt_error(last_error)

    articles = [
        {
            "source": a.get("domain") or "GDELT",
            "title": a.get("title") or "",
            "link": a.get("url") or "",
            "summary": "",
            "published": a.get("seendate"),
        }
        for a in data.get("articles", [])
        if a.get("title") and a.get("url")
    ]
    return _format(articles)


def search_historical_news(query: str, days_back: int = 7, limit: int = 10) -> str:
    """Search news beyond the RSS cache's window.

    Routes to NewsAPI.org when NEWSAPI_KEY is set and the range fits its
    free-tier window (~30 days); otherwise falls back to GDELT, which needs
    no key and covers much older date ranges.
    """
    if not query or not query.strip():
        return json.dumps({"error": "Empty search query."})

    days_back = max(1, min(int(days_back or 7), 3650))
    limit = max(1, min(int(limit or 10), 50))

    if days_back <= 30:
        result = _search_newsapi(query, days_back, limit)
        if result is not None:
            return result

    return _search_gdelt(query, days_back, limit)

"""Fetch articles from RSS feeds and cache them in SQLite.

Exposes the two functions the chatbot wires up as Claude tools:
  - fetch_latest(source, limit)
  - search_articles(query)
"""

import json
import sqlite3
import time
from datetime import datetime, timezone

import feedparser

DB_PATH = "articles.db"

FEEDS = {
    # Tech
    "techcrunch": "https://techcrunch.com/feed/",
    "hackernews": "https://news.ycombinator.com/rss",
    # General / world news
    "bbc": "https://feeds.bbci.co.uk/news/rss.xml",
    "nytimes": "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml",
    "guardian": "https://www.theguardian.com/international/rss",
    "npr": "https://feeds.npr.org/1001/rss.xml",
    "aljazeera": "https://www.aljazeera.com/xml/rss/all.xml",
}

# Re-hit a feed at most once per 10 minutes; serve from cache in between.
REFRESH_INTERVAL_SECONDS = 600

_last_refresh: dict[str, float] = {}


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS articles (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            link TEXT NOT NULL UNIQUE,
            summary TEXT,
            published TEXT,
            fetched_at TEXT NOT NULL
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
            title, summary, content='articles', content_rowid='id'
        );

        CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
            INSERT INTO articles_fts(rowid, title, summary)
            VALUES (new.id, new.title, new.summary);
        END;

        CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
            INSERT INTO articles_fts(articles_fts, rowid, title, summary)
            VALUES ('delete', old.id, old.title, old.summary);
        END;
        """
    )
    return conn


def _entry_published(entry) -> str | None:
    parsed = entry.get("published_parsed") or entry.get("updated_parsed")
    if parsed:
        return datetime.fromtimestamp(time.mktime(parsed), tz=timezone.utc).isoformat()
    return entry.get("published") or entry.get("updated")


def refresh_source(conn: sqlite3.Connection, source: str, force: bool = False) -> int:
    """Pull the RSS feed for `source` and insert any new articles. Returns count added."""
    now = time.monotonic()
    last = _last_refresh.get(source)
    if not force and last is not None and now - last < REFRESH_INTERVAL_SECONDS:
        return 0

    feed = feedparser.parse(FEEDS[source])
    added = 0
    fetched_at = datetime.now(tz=timezone.utc).isoformat()
    for entry in feed.entries:
        link = entry.get("link")
        title = entry.get("title")
        if not link or not title:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO articles (source, title, link, summary, published, fetched_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (source, title, link, entry.get("summary", ""), _entry_published(entry), fetched_at),
        )
        added += cur.rowcount
    conn.commit()
    _last_refresh[source] = now
    return added


def _rows_to_json(rows) -> str:
    articles = [
        {
            "source": row["source"],
            "title": row["title"],
            "link": row["link"],
            "summary": (row["summary"] or "")[:500],
            "published": row["published"],
        }
        for row in rows
    ]
    if not articles:
        return json.dumps({"articles": [], "note": "No matching articles found."})
    return json.dumps({"articles": articles})


def fetch_latest(conn: sqlite3.Connection, source: str = "all", limit: int = 10) -> str:
    """Return the most recent cached articles, refreshing stale feeds first."""
    source = (source or "all").lower().strip()
    if source not in FEEDS and source != "all":
        return json.dumps(
            {"error": f"Unknown source '{source}'. Valid sources: {', '.join(FEEDS)} or 'all'."}
        )

    limit = max(1, min(int(limit or 10), 50))
    sources = list(FEEDS) if source == "all" else [source]
    for s in sources:
        refresh_source(conn, s)

    if len(sources) == 1:
        rows = conn.execute(
            "SELECT * FROM articles WHERE source = ?"
            " ORDER BY COALESCE(published, fetched_at) DESC LIMIT ?",
            (sources[0], limit),
        ).fetchall()
        return _rows_to_json(rows)

    # For 'all', interleave sources round-robin so high-volume feeds
    # don't drown out the others.
    per_source = [
        conn.execute(
            "SELECT * FROM articles WHERE source = ?"
            " ORDER BY COALESCE(published, fetched_at) DESC LIMIT ?",
            (s, limit),
        ).fetchall()
        for s in sources
    ]
    rows = []
    rank = 0
    while len(rows) < limit and any(per_source):
        for source_rows in per_source:
            if rank < len(source_rows) and len(rows) < limit:
                rows.append(source_rows[rank])
        rank += 1
        if all(rank >= len(source_rows) for source_rows in per_source):
            break
    return _rows_to_json(rows)


def search_articles(conn: sqlite3.Connection, query: str, limit: int = 10) -> str:
    """Full-text search over cached article titles and summaries."""
    if not query or not query.strip():
        return json.dumps({"error": "Empty search query."})

    # Make sure the cache isn't empty/stale before searching.
    for s in FEEDS:
        refresh_source(conn, s)

    # Quote each term so FTS5 operators/punctuation in user input can't break the query.
    match = " ".join(f'"{term}"' for term in query.replace('"', " ").split())
    limit = max(1, min(int(limit or 10), 50))
    rows = conn.execute(
        "SELECT a.* FROM articles a"
        " JOIN articles_fts f ON a.id = f.rowid"
        " WHERE articles_fts MATCH ? ORDER BY f.rank LIMIT ?",
        (match, limit),
    ).fetchall()
    return _rows_to_json(rows)

"""CLI news chatbot backed by the Claude API.

Claude answers questions about current news by calling tools backed by two
data sources: an SQLite cache of RSS feeds for what's current (news_store.py),
and NewsAPI.org / GDELT for date-scoped or historical search (news_api.py).
"""

import os
import sys
from datetime import date

import anthropic

import news_api
import news_store

MODEL = "claude-opus-4-8"
MAX_TOKENS = 16000

SOURCES = list(news_store.FEEDS)
SOURCE_LIST = ", ".join(SOURCES)

TOOLS = [
    {
        "name": "fetch_latest",
        "description": (
            "Get the most recent news articles from the cached RSS feeds. "
            "Call this when the user asks what's new, what's happening, or for "
            "the latest headlines from a specific source."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "enum": SOURCES + ["all"],
                    "description": "Which feed to read. Use 'all' unless the user names a source.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Number of articles to return (1-50, default 10).",
                },
            },
            "required": ["source"],
        },
    },
    {
        "name": "search_articles",
        "description": (
            "Full-text search over cached article titles and summaries. "
            "Call this when the user asks about a specific topic, company, "
            "technology, or event (e.g. 'anything about OpenAI?')."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search terms, e.g. 'OpenAI funding'.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (1-50, default 10).",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_historical_news",
        "description": (
            "Search news older than the RSS cache covers (roughly the last day), or "
            "from outlets outside the curated source list. Call this for date-scoped "
            "requests like 'last week', 'in October', or 'a month ago', or when "
            "fetch_latest/search_articles turned up nothing relevant."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search terms, e.g. 'government shutdown'.",
                },
                "days_back": {
                    "type": "integer",
                    "description": "How many days into the past to search (default 7). Use larger values for older news.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (1-50, default 10).",
                },
            },
            "required": ["query"],
        },
    },
]

SYSTEM_PROMPT = f"""You are a friendly news assistant running in a terminal. Today's date is {date.today().isoformat()}.

You answer questions about current news using tools. fetch_latest and search_articles cover a local cache of RSS articles from these sources: {SOURCE_LIST} — but that cache only holds roughly the last day of each feed. For anything older, a specific date range, or topics the cache doesn't cover, use search_historical_news instead. When the answer depends on news content, call a tool before answering — do not answer from prior knowledge. Cite article titles and include links when referencing specific stories. If no tool finds anything relevant, say so plainly rather than guessing.

Keep responses concise and readable in a terminal — short paragraphs or brief bullet lists, no markdown tables."""


def execute_tool(conn, name: str, tool_input: dict) -> str:
    if name == "fetch_latest":
        return news_store.fetch_latest(
            conn, tool_input.get("source", "all"), tool_input.get("limit", 10)
        )
    if name == "search_articles":
        return news_store.search_articles(
            conn, tool_input.get("query", ""), tool_input.get("limit", 10)
        )
    if name == "search_historical_news":
        return news_api.search_historical_news(
            tool_input.get("query", ""),
            tool_input.get("days_back", 7),
            tool_input.get("limit", 10),
        )
    return f"Error: unknown tool '{name}'"


def run_turn(client, conn, messages: list) -> None:
    """Run one assistant turn, looping through tool calls until Claude is done."""
    while True:
        with client.messages.stream(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            thinking={"type": "adaptive"},
            tools=TOOLS,
            messages=messages,
        ) as stream:
            for text in stream.text_stream:
                print(text, end="", flush=True)
            response = stream.get_final_message()

        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason == "refusal":
            print("\n[The model declined to answer this request.]")
            return

        if response.stop_reason != "tool_use":
            print()
            return

        tool_results = []
        for block in response.content:
            if block.type == "tool_use":
                print(f"\n[calling {block.name}({block.input})]", flush=True)
                try:
                    result = execute_tool(conn, block.name, block.input)
                    tool_results.append(
                        {"type": "tool_result", "tool_use_id": block.id, "content": result}
                    )
                except Exception as exc:
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": f"Tool error: {exc}",
                            "is_error": True,
                        }
                    )
        messages.append({"role": "user", "content": tool_results})


def main() -> None:
    try:
        client = anthropic.Anthropic()
    except anthropic.AnthropicError as exc:
        print(f"Could not create API client: {exc}")
        print("Set your API key first:  export ANTHROPIC_API_KEY=sk-ant-...")
        sys.exit(1)

    conn = news_store.get_db()
    messages: list = []

    print(f"News chatbot — sources: {SOURCE_LIST}. Type 'quit' to exit.")
    if os.environ.get("NEWSAPI_KEY"):
        print("Historical search: NewsAPI key detected (used for searches within 30 days).\n")
    else:
        print(
            "Historical search: no NEWSAPI_KEY detected — using GDELT only, which can be "
            "rate-limited. Set NEWSAPI_KEY and restart for more reliable results.\n"
        )

    while True:
        try:
            user_input = input("You: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nBye!")
            break

        if not user_input:
            continue
        if user_input.lower() in ("quit", "exit"):
            print("Bye!")
            break

        checkpoint = len(messages)
        messages.append({"role": "user", "content": user_input})
        print("\nAssistant: ", end="", flush=True)

        try:
            run_turn(client, conn, messages)
        except TypeError as exc:
            # The SDK raises TypeError at request time when no credentials resolve.
            if "authentication" in str(exc).lower():
                print("\nNo API credentials found. Set your key first:")
                print("  export ANTHROPIC_API_KEY=sk-ant-...")
                sys.exit(1)
            raise
        except anthropic.AuthenticationError:
            print("\nInvalid or missing API key. Set ANTHROPIC_API_KEY and restart.")
            sys.exit(1)
        except anthropic.RateLimitError:
            print("\nRate limited by the API — wait a moment and try again.")
            del messages[checkpoint:]  # roll back the failed turn
        except anthropic.APIStatusError as exc:
            print(f"\nAPI error ({exc.status_code}): {exc.message}")
            del messages[checkpoint:]
        except anthropic.APIConnectionError:
            print("\nNetwork error — check your connection and try again.")
            del messages[checkpoint:]
        print()


if __name__ == "__main__":
    main()

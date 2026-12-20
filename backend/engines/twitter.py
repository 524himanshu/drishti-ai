from engines.base import BaseEngine, StandardPost
from typing import List
from datetime import datetime
from dotenv import load_dotenv
from pathlib import Path
import requests
import os
import secrets
import threading
import time

load_dotenv(dotenv_path=Path(__file__).parent.parent / ".env")

# /ingest/test uses one fixed keyword list. Coalesce rapid retries per worker.
_ingest_lock = threading.Lock()
_next_ingest = 0.0


class TwitterEngine(BaseEngine):
    BASE_URL = "https://api.twitterapi.io/twitter/tweet/advanced_search"

    def __init__(self, project_id: str, keywords: List[str]):
        super().__init__(project_id, keywords)
        self.status = "skipped"
        self.provider = os.getenv("TWITTER_SEARCH_PROVIDER", "twitterapi").strip().lower()
        if self.provider == "blipbird":
            self.url = "https://api.blipbird.com/twitter/tweet/advanced_search"
            self.api_key = os.getenv("BLIPBIRD_API_KEY", "").strip()
        else:
            self.url = self.BASE_URL
            self.api_key = os.getenv("TWITTER_API_KEY") if self.provider == "twitterapi" else None

    def get_latency_mode(self) -> str:
        return "realtime"

    def fetch_for_ingest(self, token: str | None, limit: int) -> List[StandardPost]:
        """Only an operator may trigger a paid read through the public demo."""
        global _next_ingest
        if self.provider == "blipbird":
            expected = os.getenv("X_INGEST_TOKEN", "").strip()
            if (not expected or expected == self.api_key or not token
                    or not secrets.compare_digest(token.encode(), expected.encode())):
                self.status = "operator_token_required"
                return []
            if not self.api_key:
                self.status = "missing_key"
                return []
            if limit <= 0:
                self.status = "skipped"
                return []
            with _ingest_lock:
                if time.monotonic() < _next_ingest:
                    self.status = "cooldown"
                    return []
                # Reserve the slot during I/O without blocking other demo calls.
                _next_ingest = float("inf")
            try:
                return self.fetch(limit)
            finally:
                # A lost response may still have cost a paid search.
                with _ingest_lock:
                    _next_ingest = time.monotonic() + 60
        return self.fetch(limit)

    def fetch(self, limit: int = 50) -> List[StandardPost]:
        if self.provider not in {"twitterapi", "blipbird"}:
            self.status = "invalid_provider"
            return []
        if limit <= 0:
            self.status = "skipped"
            return []
        posts = []
        query = " OR ".join(self.keywords) + " lang:en -is:retweet"

        headers = {
            "X-API-Key": self.api_key
        }
        params = {"query": query}
        if self.url == self.BASE_URL:
            params["maxResults"] = min(limit, 100)
        else:
            params["queryType"] = "Latest"

        try:
            if self.api_key and "placeholder" not in self.api_key and not self.api_key.startswith("your_"):
                response = requests.get(
                    self.url, headers=headers, params=params, timeout=10, allow_redirects=False
                )
                response.raise_for_status()
                data = response.json()
                tweets = data.get("tweets")
                if data.get("status") == "error" or not isinstance(tweets, list):
                    raise ValueError("Invalid search response")

                self.status = "ok"
                for tweet in tweets[:min(limit, 100)]:
                    post = self.normalize(
                        raw_id=tweet["id"],
                        source="twitter",
                        source_url=f"https://twitter.com/i/web/status/{tweet['id']}",
                        content=tweet["text"],
                        author=tweet.get("author", {}).get("userName", "unknown"),
                        timestamp=datetime.strptime(
                            tweet["createdAt"], "%a %b %d %H:%M:%S +0000 %Y"
                        ),
                    )
                    posts.append(post)
            else:
                self.status = "missing_key"
        except Exception:
            self.status = "search_failed"
            print("TwitterEngine search failed")

        return posts

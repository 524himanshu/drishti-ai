import hashlib
import os
import unittest
from unittest.mock import patch

from engines.twitter import TwitterEngine


@patch.dict(os.environ, {"TWITTER_API_KEY": "old"}, clear=True)
@patch("engines.twitter.requests.get")
class TwitterEngineTests(unittest.TestCase):
    def test_search_preserves_author_hash_and_applies_limit_locally(self, get):
        os.environ.update(TWITTER_SEARCH_PROVIDER="blipbird", BLIPBIRD_API_KEY="new")
        tweet = {
            "id": "123", "text": "Example keyword", "author": {"userName": "demo"},
            "createdAt": "Wed Apr 22 17:36:07 +0000 2026",
        }
        get.return_value.json.return_value = {"tweets": [tweet, dict(tweet, id="124")]}
        engine = TwitterEngine("project", ["keyword"])
        self.assertEqual(engine.fetch(0), [])
        posts = engine.fetch(1)
        get.assert_called_once_with(
            "https://api.blipbird.com/twitter/tweet/advanced_search",
            headers={"X-API-Key": "new"},
            params={"query": "keyword lang:en -is:retweet", "queryType": "Latest"},
            timeout=10, allow_redirects=False,
        )
        self.assertEqual([post.raw_id for post in posts], ["123"])
        self.assertEqual(posts[0].author_hash, hashlib.sha256(b"demo").hexdigest())
        self.assertEqual(posts[0].keywords_matched, ["keyword"])

    def test_missing_selected_key_skips_search(self, get):
        os.environ["TWITTER_SEARCH_PROVIDER"] = "blipbird"
        self.assertEqual(TwitterEngine("project", ["term"]).fetch(), [])
        get.assert_not_called()

    def test_legacy_failure_does_not_trigger_paid_fallback(self, get):
        os.environ["BLIPBIRD_API_KEY"] = "unused"
        get.return_value.raise_for_status.side_effect = ValueError("410 Gone")
        self.assertEqual(TwitterEngine("project", ["term"]).fetch(), [])
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], TwitterEngine.BASE_URL)
        self.assertEqual(get.call_args.kwargs["headers"]["X-API-Key"], "old")

    def test_anonymous_and_wrong_tokens_never_start_paid_reads(self, get):
        os.environ.update(TWITTER_SEARCH_PROVIDER="blipbird", BLIPBIRD_API_KEY="new")
        engine = TwitterEngine("demo", ["term"])
        self.assertEqual(engine.fetch_for_ingest(None, 10), [])
        os.environ["X_INGEST_TOKEN"] = "operator"
        for token in (None, "", "wrong", "new"):
            self.assertEqual(engine.fetch_for_ingest(token, 10), [])
            self.assertEqual(engine.status, "operator_token_required")
        os.environ["X_INGEST_TOKEN"] = "new"
        self.assertEqual(engine.fetch_for_ingest("new", 10), [])
        get.assert_not_called()

    def test_retry_of_authorized_ingest_uses_one_search(self, get):
        os.environ.update(TWITTER_SEARCH_PROVIDER="blipbird", BLIPBIRD_API_KEY="new",
                          X_INGEST_TOKEN="operator")
        get.return_value.json.return_value = {"tweets": []}
        with patch("engines.twitter._next_ingest", 0.0):
            engine = TwitterEngine("demo", ["term"])
            engine.fetch_for_ingest("operator", 10)
            self.assertEqual(engine.status, "ok")
            retry = TwitterEngine("demo", ["term"])
            retry.fetch_for_ingest("operator", 10)
            self.assertEqual(retry.status, "cooldown")
        get.assert_called_once()
        self.assertEqual(get.call_args.kwargs["headers"], {"X-API-Key": "new"})

    def test_slow_timeout_blocks_overlaps_and_starts_cooldown_on_completion(self, get):
        os.environ.update(TWITTER_SEARCH_PROVIDER="blipbird", BLIPBIRD_API_KEY="new",
                          X_INGEST_TOKEN="operator")
        first = TwitterEngine("demo", ["term"])
        overlap = TwitterEngine("demo", ["term"])
        retry = TwitterEngine("demo", ["term"])
        get.return_value.json.return_value = {"tweets": []}
        with patch("engines.twitter._next_ingest", 0.0), patch("engines.twitter.time.monotonic") as clock:
            def slow_search(*args, **kwargs):
                get.side_effect = None
                clock.return_value = 165.0
                overlap.fetch_for_ingest("operator", 10)
                raise TimeoutError("response lost")

            clock.return_value = 100.0
            get.side_effect = slow_search
            first.fetch_for_ingest("operator", 10)
            self.assertEqual(first.status, "search_failed")
            self.assertEqual(overlap.status, "cooldown")
            clock.return_value = 224.0
            retry.fetch_for_ingest("operator", 10)
            self.assertEqual(retry.status, "cooldown")
            get.assert_called_once()
            clock.return_value = 225.0
            retry.fetch_for_ingest("operator", 10)
            self.assertEqual(retry.status, "ok")
            self.assertEqual(get.call_count, 2)

    def test_zero_limit_does_not_consume_paid_search_slot(self, get):
        os.environ.update(TWITTER_SEARCH_PROVIDER="blipbird", BLIPBIRD_API_KEY="new",
                          X_INGEST_TOKEN="operator")
        get.return_value.json.return_value = {"tweets": []}
        with patch("engines.twitter._next_ingest", 0.0):
            engine = TwitterEngine("demo", ["term"])
            engine.fetch_for_ingest("operator", 0)
            self.assertEqual(engine.status, "skipped")
            get.assert_not_called()
            engine.fetch_for_ingest("operator", 10)
            self.assertEqual(engine.status, "ok")
            get.assert_called_once()

    def test_distinguishes_configuration_and_search_errors_from_empty_results(self, get):
        os.environ["TWITTER_SEARCH_PROVIDER"] = "typo"
        engine = TwitterEngine("demo", ["term"])
        engine.fetch(10)
        self.assertEqual(engine.status, "invalid_provider")
        get.assert_not_called()
        os.environ.update(TWITTER_SEARCH_PROVIDER="blipbird", BLIPBIRD_API_KEY="new")
        get.return_value.json.return_value = {"status": "error"}
        engine = TwitterEngine("demo", ["term"])
        self.assertEqual(engine.fetch(10), [])
        self.assertEqual(engine.status, "search_failed")

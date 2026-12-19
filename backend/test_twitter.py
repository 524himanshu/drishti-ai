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

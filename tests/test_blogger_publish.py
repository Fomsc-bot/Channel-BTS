"""Unit tests for src/blogger_publish.py."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from src.blogger_publish import (
    _DRY_RUN_ARTICLE,
    build_blogger_post_html,
    ensure_adsense_policy_pages,
    validate_adsense_compliance,
)


class TestBloggerPublish(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="blogger_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_adsense_compliance_accepts_valid_long_form_article(self):
        result = validate_adsense_compliance(_DRY_RUN_ARTICLE)
        self.assertTrue(result["compliant"], msg=result["issues"])
        self.assertGreaterEqual(result["word_count"], 600)

    def test_adsense_compliance_blocks_thin_and_prohibited_content(self):
        thin = {
            "title": "Short BTS Update",
            "sections": [{"heading": "One", "paragraphs": ["Too short."]}],
            "listen_script": "Short.",
        }
        thin_res = validate_adsense_compliance(thin)
        self.assertFalse(thin_res["compliant"])
        self.assertTrue(any("Thin content" in issue for issue in thin_res["issues"]))

        prohibited = dict(_DRY_RUN_ARTICLE)
        prohibited["listen_script"] = "Please click on the ads to support us!"
        proh_res = validate_adsense_compliance(prohibited)
        self.assertFalse(proh_res["compliant"])
        self.assertTrue(any("Prohibited AdSense pattern" in issue for issue in proh_res["issues"]))

    def test_adsense_compliance_blocks_duplicate_title(self):
        history_path = self.tmp / "blogger_history.json"
        history_path.write_text(
            json.dumps({"posts": [{"title": _DRY_RUN_ARTICLE["title"]}]}),
            encoding="utf-8",
        )
        res = validate_adsense_compliance(_DRY_RUN_ARTICLE, history_path=history_path)
        self.assertFalse(res["compliant"])
        self.assertTrue(any("Duplicate article" in issue for issue in res["issues"]))

    def test_html_includes_listen_player_readable_article_and_read_also(self):
        related = [
            {"title": "Previous BTS Chart Record", "url": "https://example.blogspot.com/2026/01/record.html"},
        ]
        source = {"source": "Soompi", "article_url": "https://www.soompi.com/article/123"}
        rendered = build_blogger_post_html(
            article=_DRY_RUN_ARTICLE,
            source_item=source,
            related_posts=related,
            audio_url="https://cdn.example.com/article_audio.mp3",
        )

        # Listen controls + hosted audio + Web Speech fallback
        self.assertIn("bts-listen-play", rendered)
        self.assertIn("bts-listen-pause", rendered)
        self.assertIn("bts-listen-stop", rendered)
        self.assertIn("speechSynthesis", rendered)
        self.assertIn("https://cdn.example.com/article_audio.mp3", rendered)

        # Readable article + Read Also + Source attribution
        self.assertIn("Key Takeaways", rendered)
        self.assertIn("Read Also", rendered)
        self.assertIn("Previous BTS Chart Record", rendered)
        self.assertIn("https://www.soompi.com/article/123", rendered)

    def test_ensure_adsense_policy_pages_creates_missing_pages(self):
        blogger = MagicMock()
        blogger.pages.return_value.list.return_value.execute.return_value = {
            "items": [{"title": "About"}]
        }
        blogger.pages.return_value.insert.return_value.execute.return_value = {
            "url": "https://example.blogspot.com/p/privacy-policy.html"
        }

        res = ensure_adsense_policy_pages(
            blogger=blogger,
            blog_id="123456",
            blog_name="BTS Spotlight",
            blog_url="https://example.blogspot.com",
            dry_run=False,
        )

        statuses = {r["title"]: r["status"] for r in res}
        self.assertEqual(statuses["About"], "exists")
        self.assertEqual(statuses["Privacy Policy"], "created")
        self.assertEqual(statuses["Contact"], "created")
        self.assertEqual(statuses["Disclaimer"], "created")
        self.assertEqual(blogger.pages.return_value.insert.call_count, 3)


if __name__ == "__main__":
    unittest.main()

"""Tests for the two autonomous viral growth agents and upgraded media pipeline."""

import json
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from src.agents.performance_agent import PerformanceAgent
from src.agents.pre_publish_agent import PrePublishAgent
from src.agents.strategy_store import load_strategy, save_strategy
from src.build_video import build_video, create_short_thumbnail
from src.generate_audio import _generate_vtt_timestamps


class TestPrePublishAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="prepub_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _create_sample_artifacts(self, make_real_media: bool = False) -> dict[str, Path]:
        script = {
            "hook_text": "Jungkook Breaks Global Record",
            "title": "Jungkook Breaks Global Streaming Record",
            "viewer_question": "Which Jungkook track did you stream the most?",
            "narration": (
                "Jungkook just crossed another massive streaming milestone on global charts according to Soompi. "
                "Listeners pushed his solo release back into the top rankings worldwide this week. "
                "That momentum keeps BTS solo artistry at the center of global pop conversation. "
                "Subscribe for more source-checked BTS updates. Which Jungkook track did you stream the most?"
            ),
            "sentences": [
                {"text": "Jungkook just crossed another massive streaming milestone on global charts according to Soompi.", "keywords": ["concert", "stage"]},
                {"text": "Subscribe for more source-checked BTS updates.", "keywords": ["army", "lights"]},
            ],
            "title_keyword": "Jungkook",
            "word_count": 53,
            "niche": "bts",
        }
        metadata = {
            "title": "Some Long Unoptimized Title About Music Without Proper Tagging Here",
            "description": "Source report (Soompi): https://www.soompi.com/example\n\nIndependent fan commentary.",
            "tags": ["kpop"],
            "categoryId": "10",
            "privacyStatus": "public",
        }
        script_path = self.tmp / "script.json"
        meta_path = self.tmp / "metadata.json"
        script_path.write_text(json.dumps(script), encoding="utf-8")
        meta_path.write_text(json.dumps(metadata), encoding="utf-8")

        audio_path = self.tmp / "narration.mp3"
        vtt_path = self.tmp / "narration.vtt"
        video_path = self.tmp / "final_video.mp4"
        thumb_path = self.tmp / "shorts_thumbnail.jpg"
        img_path = self.tmp / "source.jpg"
        Image.new("RGB", (900, 600), (95, 45, 160)).save(img_path, "JPEG")

        if make_real_media and shutil.which("ffmpeg"):
            subprocess.run(
                [
                    "ffmpeg", "-y", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=14",
                    "-af", "volume=-10dB",
                    "-c:a", "libmp3lame", "-b:a", "128k",
                    str(audio_path),
                ],
                check=True,
                capture_output=True,
            )
            _generate_vtt_timestamps(script["narration"], 14.0, vtt_path)
            (self.tmp / "audio_meta.json").write_text(json.dumps({"duration_seconds": 14.0}), encoding="utf-8")
            build_video(img_path, audio_path, vtt_path, script_path, video_path)
            create_short_thumbnail(img_path, script["hook_text"], thumb_path)
        else:
            audio_path.write_bytes(b"")
            _generate_vtt_timestamps(script["narration"], 18.0, vtt_path)
            video_path.write_bytes(b"\x00" * 1024)

        return {
            "script": script_path,
            "metadata": meta_path,
            "audio": audio_path,
            "vtt": vtt_path,
            "video": video_path,
            "thumb": thumb_path,
        }

    def test_gate_approves_and_optimizes_real_render(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        paths = self._create_sample_artifacts(make_real_media=True)
        agent = PrePublishAgent(mode="shorts", dry_run=False)
        with patch("src.agents.pre_publish_agent.has_any_llm_key", return_value=False):
            report = agent.run_gate(
                script_path=paths["script"],
                metadata_path=paths["metadata"],
                audio_path=paths["audio"],
                vtt_path=paths["vtt"],
                video_path=paths["video"],
                thumbnail_path=paths["thumb"],
            )

        self.assertIn(report["status"], {"APPROVED", "FIXED_AND_APPROVED"})
        self.assertGreaterEqual(report["overall_score"], 75.0)
        self.assertEqual(report["pillars"]["video_render"]["width"], 1080)
        self.assertEqual(report["pillars"]["video_render"]["height"], 1920)
        updated_meta = json.loads(paths["metadata"].read_text(encoding="utf-8"))
        self.assertLessEqual(len(updated_meta["title"]), 60)
        self.assertIn("BTS", updated_meta["title"])

    def test_gate_blocks_non_bts_and_missing_video(self):
        paths = self._create_sample_artifacts(make_real_media=False)
        script = json.loads(paths["script"].read_text(encoding="utf-8"))
        script["narration"] = "Luxury houses have huge swimming pools and marble kitchens for wealthy buyers."
        script["hook_text"] = "Mega Mansion Tour"
        script["title"] = "Mega Mansion"
        paths["script"].write_text(json.dumps(script), encoding="utf-8")
        paths["video"].unlink()

        agent = PrePublishAgent(mode="shorts", dry_run=False)
        with patch("src.agents.pre_publish_agent.has_any_llm_key", return_value=False):
            report = agent.run_gate(
                script_path=paths["script"],
                metadata_path=paths["metadata"],
                audio_path=paths["audio"],
                vtt_path=paths["vtt"],
                video_path=paths["video"],
                thumbnail_path=paths["thumb"],
            )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertTrue(len(report["critical_failures"]) >= 2)


class TestPerformanceAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="perf_test_"))
        self.strategy_path = self.tmp / "channel_strategy.json"
        save_strategy(load_strategy(Path("nonexistent_seed.json")), self.strategy_path)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_performance_agent_plans_and_executes_actions(self):
        now = datetime.now(timezone.utc)
        snapshot = {
            "channel": {"channel_id": "UC123", "title": "BTS Spotlight", "subscribers": 1200},
            "analytics_enabled": False,
            "videos": [
                {
                    "video_id": "vid_viral",
                    "is_short": True,
                    "duration_seconds": 25,
                    "published_at": (now - timedelta(hours=8)).isoformat(),
                    "age_hours": 8.0,
                    "title": "Jungkook Surprises ARMY With New Stage Detail | BTS",
                    "description": "Source...",
                    "tags": ["BTS"],
                    "category_id": "10",
                    "views": 1800,
                    "likes": 220,
                    "comments": 35,
                    "views_per_hour": 225.0,
                    "engagement_rate": 0.1417,
                    "analytics": {},
                    "comment_signals": {"host_commented": False, "unreplied_count": 2, "sample_comments": ["Love JK!"]},
                },
                {
                    "video_id": "vid_weak",
                    "is_short": True,
                    "duration_seconds": 28,
                    "published_at": (now - timedelta(hours=30)).isoformat(),
                    "age_hours": 30.0,
                    "title": "BTS News Update Today",
                    "description": "Report about RM's museum exhibition.",
                    "tags": ["BTS"],
                    "category_id": "10",
                    "views": 12,
                    "likes": 0,
                    "comments": 0,
                    "views_per_hour": 0.4,
                    "engagement_rate": 0.0,
                    "analytics": {},
                    "comment_signals": {"host_commented": True, "unreplied_count": 0, "sample_comments": []},
                },
            ],
        }

        agent = PerformanceAgent(dry_run=False, strategy_path=self.strategy_path)
        agent.youtube = MagicMock()
        agent._classify_videos(snapshot["videos"])

        self.assertEqual(snapshot["videos"][0]["performance_tier"], "viral")
        self.assertEqual(snapshot["videos"][1]["performance_tier"], "underperforming")

        with patch("src.agents.performance_agent.has_any_llm_key", return_value=False), \
             patch("src.reply_comments.fetch_and_reply_comments", return_value=[{"posted": True}]):
            planned = agent.plan_actions(snapshot)
            executed = agent.execute_actions(planned, snapshot)

        action_names = {item["action"] for item in executed}
        self.assertIn("promote_viral_topic", action_names)
        self.assertIn("trigger_followup_short", action_names)
        self.assertIn("post_engagement_comment", action_names)
        self.assertIn("deprioritize_weak_pattern", action_names)

        updated_strategy = load_strategy(self.strategy_path)
        self.assertTrue(len(updated_strategy["priority_topics"]) >= 1)
        self.assertTrue(len(updated_strategy["top_performing_videos"]) >= 1)
        self.assertTrue(len(updated_strategy["action_history"]) >= 4)


if __name__ == "__main__":
    unittest.main()

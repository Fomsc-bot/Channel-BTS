"""Unit tests for src/reply_comments.py."""

import unittest
from unittest.mock import MagicMock, patch

from googleapiclient.errors import HttpError

from src.reply_comments import (
    _is_spam,
    fetch_and_reply_comments,
    scan_channel_and_reply,
)


def _make_thread(
    comment_id: str,
    video_id: str,
    author: str,
    author_channel: str,
    text: str,
    replies=None,
    total_reply_count: int = 0,
):
    return {
        "snippet": {
            "videoId": video_id,
            "totalReplyCount": total_reply_count,
            "topLevelComment": {
                "id": comment_id,
                "snippet": {
                    "textDisplay": text,
                    "authorDisplayName": author,
                    "authorChannelId": {"value": author_channel},
                },
            },
        },
        "replies": {"comments": replies or []},
    }


class TestReplyComments(unittest.TestCase):
    def test_spam_and_short_filter(self):
        self.assertTrue(_is_spam(""))
        self.assertTrue(_is_spam("a"))
        self.assertTrue(_is_spam("check out my channel https://bit.ly/foo"))
        self.assertTrue(_is_spam("sub4sub please"))
        self.assertFalse(_is_spam("Love this! 💜"))
        self.assertFalse(_is_spam("Jungkook killed this stage!"))

    def test_scan_channel_replies_to_any_video_with_video_context(self):
        youtube = MagicMock()

        threads = [
            # Own comment -> should be skipped
            _make_thread("c_own", "vid_1", "BTS Spotlight", "UC_OWN", "Thanks for watching!"),
            # Spam -> should be skipped
            _make_thread("c_spam", "vid_1", "Spammer", "UC_SPAM", "sub4sub check out my channel"),
            # Already replied -> should be skipped
            _make_thread(
                "c_done",
                "vid_1",
                "Fan1",
                "UC_FAN1",
                "Jimin's vocals here are unreal!",
                replies=[{"snippet": {"authorChannelId": {"value": "UC_OWN"}}}],
                total_reply_count=1,
            ),
            # Short genuine comment on video 1 -> should reply
            _make_thread("c_new1", "vid_1", "Armygirl", "UC_FAN2", "Love this! 💜"),
            # Comment on a different (older/longform) video 2 -> should reply with vid_2 context
            _make_thread("c_new2", "vid_2", "Carlos", "UC_FAN3", "What song is playing in the intro?"),
        ]

        youtube.commentThreads.return_value.list.return_value.execute.return_value = {
            "items": threads
        }
        youtube.videos.return_value.list.return_value.execute.return_value = {
            "items": [
                {
                    "id": "vid_1",
                    "snippet": {
                        "title": "Jungkook Golden Stage Moment #Shorts",
                        "description": "Jungkook performing Standing Next to You live.",
                    },
                },
                {
                    "id": "vid_2",
                    "snippet": {
                        "title": "BTS Full Documentary: Road to Wembley",
                        "description": "Featuring Boy With Luv and Mikrokosmos.",
                    },
                },
            ]
        }
        youtube.comments.return_value.insert.return_value.execute.return_value = {"id": "reply_ok"}

        captured_prompts = []

        def fake_llm(system_prompt, user_prompt, **kwargs):
            captured_prompts.append(user_prompt)
            if "vid_1" in user_prompt or "Jungkook" in user_prompt:
                return {"reply": "right?! that jungkook stage is unforgettable 💜"}
            return {"reply": "that intro track is Boy With Luv! 🫰"}

        with patch("src.reply_comments.has_any_llm_key", return_value=True), \
             patch("src.reply_comments.call_free_llm_json", side_effect=fake_llm), \
             patch("src.reply_comments.time.sleep"):
            results = scan_channel_and_reply(
                youtube=youtube,
                channel_id="UC_OWN",
                uploads_playlist_id="UU_OWN",
                max_replies=10,
                dry_run=False,
            )

        self.assertEqual(len(results), 2)
        self.assertTrue(all(r["posted"] for r in results))
        self.assertEqual(results[0]["video_id"], "vid_1")
        self.assertEqual(results[1]["video_id"], "vid_2")

        # Verify video titles/context were passed into LLM prompts
        self.assertIn("Jungkook Golden Stage Moment", captured_prompts[0])
        self.assertIn("BTS Full Documentary: Road to Wembley", captured_prompts[1])

        # Verify YouTube comments.insert was called twice with the right parentIds
        insert_calls = youtube.comments.return_value.insert.call_args_list
        self.assertEqual(len(insert_calls), 2)
        self.assertEqual(insert_calls[0].kwargs["body"]["snippet"]["parentId"], "c_new1")
        self.assertEqual(insert_calls[1].kwargs["body"]["snippet"]["parentId"], "c_new2")

    def test_llm_failure_does_not_post_generic_reply(self):
        youtube = MagicMock()
        youtube.videos.return_value.list.return_value.execute.return_value = {
            "items": [{"id": "vid_1", "snippet": {"title": "BTS Update", "description": "News"}}]
        }
        youtube.commentThreads.return_value.list.return_value.execute.return_value = {
            "items": [_make_thread("c_1", "vid_1", "Fan", "UC_FAN", "When is the next comeback?")]
        }

        with patch("src.reply_comments.has_any_llm_key", return_value=False):
            results = fetch_and_reply_comments(youtube, "vid_1", topic="BTS", dry_run=False, channel_id="UC_OWN")

        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["posted"])
        self.assertIsNone(results[0]["reply"])
        youtube.comments.return_value.insert.assert_not_called()

    def test_scan_channel_falls_back_to_uploads_playlist_on_http_error(self):
        youtube = MagicMock()
        resp_mock = MagicMock(status=400, reason="Bad Request")
        http_err = HttpError(resp=resp_mock, content=b"error")

        # First call (allThreadsRelatedToChannelId) raises HttpError, second call (videoId) succeeds
        youtube.commentThreads.return_value.list.return_value.execute.side_effect = [
            http_err,
            {"items": [_make_thread("c_fb", "vid_u1", "Fan", "UC_F", "So proud of BTS!")]},
        ]
        youtube.playlistItems.return_value.list.return_value.execute.return_value = {
            "items": [{"contentDetails": {"videoId": "vid_u1"}}]
        }
        youtube.videos.return_value.list.return_value.execute.return_value = {
            "items": [{"id": "vid_u1", "snippet": {"title": "BTS Chart Record", "description": "Record"}}]
        }

        with patch("src.reply_comments.has_any_llm_key", return_value=True), \
             patch("src.reply_comments.call_free_llm_json", return_value={"reply": "so proud of them too! 💜"}):
            results = scan_channel_and_reply(
                youtube=youtube,
                channel_id="UC_OWN",
                uploads_playlist_id="UU_OWN",
                max_replies=5,
                dry_run=True,
            )

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["dry_run"])
        self.assertEqual(results[0]["video_id"], "vid_u1")


if __name__ == "__main__":
    unittest.main()

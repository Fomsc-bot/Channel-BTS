"""Tests for YouTube OAuth channel verification."""

import unittest
from unittest.mock import MagicMock, patch

from src.setup_oauth import verify_youtube_channel


class TestYouTubeChannelVerification(unittest.TestCase):
    def setUp(self):
        self.youtube = MagicMock()
        self.youtube.channels.return_value.list.return_value.execute.return_value = {
            "items": [
                {
                    "id": "UC_NEW",
                    "snippet": {"title": "New Channel"},
                }
            ]
        }

    @patch("src.setup_oauth.build")
    def test_accepts_matching_channel_id(self, build):
        build.return_value = self.youtube

        channel = verify_youtube_channel(MagicMock(), "UC_NEW")

        self.assertEqual(channel["id"], "UC_NEW")
        self.assertEqual(channel["snippet"]["title"], "New Channel")
        self.youtube.channels.return_value.list.assert_called_once_with(
            part="snippet", mine=True
        )

    @patch("src.setup_oauth.build")
    def test_rejects_mismatched_channel_id(self, build):
        build.return_value = self.youtube

        with self.assertRaisesRegex(ValueError, "no replacement credentials"):
            verify_youtube_channel(MagicMock(), "UC_OLD")

    @patch("src.setup_oauth.build")
    def test_rejects_authorization_without_a_channel(self, build):
        build.return_value = self.youtube
        self.youtube.channels.return_value.list.return_value.execute.return_value = {}

        with self.assertRaisesRegex(RuntimeError, "returned no channel"):
            verify_youtube_channel(MagicMock(), "UC_NEW")


if __name__ == "__main__":
    unittest.main()

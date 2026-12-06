"""
reply_comments.py — Auto-reply to YouTube comments across all channel content.

Scans recent comments across the entire channel (Shorts & long-form videos)
or a specific video, fetches each video's actual title/description for context,
and uses free-tier LLMs (Groq primary via GROQ_API_KEY, Gemini fallback via
GEMINI_API_KEY) to generate warm, relevant, human-sounding replies.

Skips:
  - Own channel comments
  - Spam / self-promo comments
  - Comments the channel has already replied to
  - Empty or 1-character noise

Usage:
    python src/reply_comments.py --channel-scan
    python src/reply_comments.py --video-id <YT_VIDEO_ID>
    python src/reply_comments.py --video-id <YT_VIDEO_ID> --dry-run
    python src/reply_comments.py --auto
"""

import argparse
import base64
import json
import logging
import os
import random
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from googleapiclient.errors import HttpError

# Ensure repository root is importable when invoked as `python src/reply_comments.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.agents.llm_client import call_free_llm_json, has_any_llm_key

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("reply_comments")

# ── Config ─────────────────────────────────────────────────────────────────────
MIN_COMMENT_LENGTH = 2
DEFAULT_MAX_REPLIES_PER_RUN = 20
DEFAULT_MAX_REPLIES_PER_VIDEO = 10
DEFAULT_MAX_VIDEOS_TO_SCAN = 15

SPAM_KEYWORDS = [
    "subscribe back", "sub4sub", "sub 4 sub", "check out my", "visit my channel",
    "click here", "free money", "earn $", "http://", "https://", "bit.ly",
    "tinyurl.com", "follow me back", "promo", "discount", "giveaway", "dm me",
    "whatsapp", "telegram", "onlyfans", "crypto", "nft", "forex", "binary option",
]

# ── LLM Reply Prompt ───────────────────────────────────────────────────────────
REPLY_SYSTEM_PROMPT = """You are a real BTS ARMY who runs the YouTube channel "BTS Spotlight".
You genuinely love BTS and their music, and you reply to people who comment on your videos.

Your personality:
- Warm, friendly, genuine, and conversational
- You type like a real person, not a corporate brand or bot
- You're knowledgeable about BTS (members: RM, Jin, SUGA, j-hope, Jimin, V, Jungkook; songs, albums, concerts, inside jokes)
- You show genuine appreciation and engage with what the commenter actually wrote

Rules:
1. Directly respond to the specific point, question, reaction, or member mentioned in the comment, using the video's title/topic as context.
2. Keep replies concise and natural: 1–2 sentences, max 30 words.
3. Use at most 1–2 emojis (e.g., 💜, 🫰, 🥺, 😭, 🔥) and only when natural.
4. NEVER ask people to subscribe, like, or follow.
5. NEVER be negative about any member or any other group.
6. NEVER mention controversy, dating rumors, military service complaints, or politics.
7. Vary your phrasing — never use generic robotic templates.
8. If the comment is in a language other than English, reply in that same language.
9. Return JSON with a single key: {"reply": "..."}.
"""

REPLY_USER_TEMPLATE = """Video title: "{video_title}"
Video context: "{video_context}"
Commenter ({author}) wrote: "{comment}"

Write a relevant, natural reply (1–2 sentences, max 30 words) responding directly to {author}'s comment."""


def _generate_relevant_reply(
    comment_text: str,
    video_title: str,
    video_context: str = "",
    author: str = "ARMY",
) -> Optional[str]:
    """
    Generate a relevant, context-aware reply using free-tier LLMs
    (Groq primary -> Gemini fallback). Returns None if generation fails.
    """
    if not has_any_llm_key():
        logger.error("Neither GROQ_API_KEY nor GEMINI_API_KEY is set.")
        return None

    clean_title = (video_title or "BTS Spotlight").strip()[:150]
    clean_context = (video_context or clean_title).strip()[:300]
    clean_comment = comment_text.strip()[:400]
    clean_author = (author or "ARMY").strip()[:60]

    user_prompt = REPLY_USER_TEMPLATE.format(
        video_title=clean_title,
        video_context=clean_context,
        author=clean_author,
        comment=clean_comment,
    )

    schema = {
        "name": "comment_reply",
        "schema": {
            "type": "object",
            "properties": {
                "reply": {"type": "string"},
            },
            "required": ["reply"],
            "additionalProperties": False,
        },
    }

    try:
        result = call_free_llm_json(
            system_prompt=REPLY_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            json_schema=schema,
            temperature=0.75,
            max_tokens=160,
        )
        reply = str(result.get("reply", "")).strip()
        reply = reply.strip('"').strip("'").strip()
        # Normalize accidental multi-line whitespace into clean single spaces
        reply = re.sub(r"\s+", " ", reply)
        if reply:
            logger.info(f"💬 Generated reply: {reply}")
            return reply
        logger.warning("LLM returned an empty reply.")
    except Exception as exc:
        logger.error(f"Failed to generate reply via LLM: {exc}")

    return None


# ── YouTube helpers ────────────────────────────────────────────────────────────

def _get_youtube_service():
    """Build YouTube API service from YOUTUBE_CREDENTIALS_JSON."""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds_b64 = os.environ.get("YOUTUBE_CREDENTIALS_JSON", "").strip()
    if not creds_b64:
        logger.warning("YOUTUBE_CREDENTIALS_JSON not set.")
        return None

    try:
        decoded = base64.b64decode(creds_b64).decode("utf-8")
        creds_data = json.loads(decoded)
    except Exception as e:
        logger.error(f"Failed to decode YOUTUBE_CREDENTIALS_JSON: {e}")
        return None

    # Support flat or nested credential formats
    if "refresh_token" in creds_data:
        inner = dict(creds_data)
    elif "installed" in creds_data:
        inner = dict(creds_data["installed"])
        inner["refresh_token"] = creds_data.get("refresh_token", inner.get("refresh_token"))
    elif "web" in creds_data:
        inner = dict(creds_data["web"])
        inner["refresh_token"] = creds_data.get("refresh_token", inner.get("refresh_token"))
    else:
        logger.error("Cannot determine credential structure in YOUTUBE_CREDENTIALS_JSON.")
        return None

    if not inner.get("refresh_token"):
        logger.error("No refresh_token found in YOUTUBE_CREDENTIALS_JSON.")
        return None

    credentials = Credentials(
        token=inner.get("access_token"),
        refresh_token=inner["refresh_token"],
        client_id=inner.get("client_id"),
        client_secret=inner.get("client_secret"),
        token_uri=inner.get("token_uri", "https://oauth2.googleapis.com/token"),
    )
    logger.info("YouTube credentials loaded for comment replies.")
    return build("youtube", "v3", credentials=credentials)


def _get_channel_info(youtube) -> Tuple[Optional[str], Optional[str]]:
    """Return (channel_id, uploads_playlist_id) for the authenticated channel."""
    try:
        resp = youtube.channels().list(part="id,contentDetails", mine=True).execute()
        items = resp.get("items", [])
        if items:
            item = items[0]
            channel_id = item.get("id")
            uploads_id = (
                item.get("contentDetails", {})
                .get("relatedPlaylists", {})
                .get("uploads")
            )
            return channel_id, uploads_id
    except HttpError as e:
        logger.error(f"Failed to get channel info: {e}")
    except Exception as e:
        logger.error(f"Unexpected error getting channel info: {e}")
    return None, None


def _get_recent_video_ids_from_uploads(
    youtube, uploads_playlist_id: str, max_results: int = DEFAULT_MAX_VIDEOS_TO_SCAN
) -> List[str]:
    """Get recent uploaded video IDs using the uploads playlist (1 quota unit)."""
    try:
        resp = youtube.playlistItems().list(
            part="contentDetails",
            playlistId=uploads_playlist_id,
            maxResults=min(50, max_results),
        ).execute()
        return [
            item["contentDetails"]["videoId"]
            for item in resp.get("items", [])
            if item.get("contentDetails", {}).get("videoId")
        ]
    except HttpError as e:
        logger.error(f"Failed to list uploads playlist items: {e}")
        return []


def _fetch_video_metadata_map(youtube, video_ids: List[str]) -> Dict[str, Dict[str, str]]:
    """Batch-fetch video titles and descriptions for accurate reply context."""
    meta_map: Dict[str, Dict[str, str]] = {}
    unique_ids = [vid for vid in dict.fromkeys(video_ids) if vid]
    if not unique_ids:
        return meta_map

    for i in range(0, len(unique_ids), 50):
        batch = unique_ids[i : i + 50]
        try:
            resp = youtube.videos().list(
                part="snippet",
                id=",".join(batch),
            ).execute()
            for item in resp.get("items", []):
                vid = item.get("id")
                snippet = item.get("snippet", {})
                if vid:
                    meta_map[vid] = {
                        "title": snippet.get("title", "BTS Spotlight"),
                        "description": snippet.get("description", ""),
                    }
        except HttpError as e:
            logger.warning(f"Failed to fetch video metadata for batch: {e}")

    return meta_map


def _is_spam(comment_text: str) -> bool:
    """Return True if the comment looks like spam or empty noise."""
    cleaned = (comment_text or "").strip()
    if len(cleaned) < MIN_COMMENT_LENGTH:
        logger.info(f"⏭️  Skipping very short comment: '{cleaned}'")
        return True

    lower = cleaned.lower()
    for kw in SPAM_KEYWORDS:
        if kw in lower:
            logger.info(f"⏭️  Skipping spam (matched '{kw}'): {cleaned[:50]}")
            return True
    return False


def _has_channel_replied(
    youtube, thread: dict, channel_id: Optional[str]
) -> bool:
    """Return True if our channel has already replied to this comment thread."""
    if not channel_id:
        return False

    snippet = thread.get("snippet", {})
    comment_id = snippet.get("topLevelComment", {}).get("id")
    replies_data = thread.get("replies", {}).get("comments", [])

    for reply in replies_data:
        reply_channel = reply.get("snippet", {}).get("authorChannelId", {}).get("value", "")
        if reply_channel == channel_id:
            return True

    # If totalReplyCount exceeds inline replies returned by commentThreads, check via comments.list
    if comment_id and snippet.get("totalReplyCount", 0) > len(replies_data):
        try:
            all_replies = youtube.comments().list(
                part="snippet",
                parentId=comment_id,
                maxResults=100,
                textFormat="plainText",
            ).execute()
            for r in all_replies.get("items", []):
                rc = r.get("snippet", {}).get("authorChannelId", {}).get("value", "")
                if rc == channel_id:
                    return True
        except HttpError as e:
            logger.warning(f"Could not verify full replies for {comment_id}: {e}")

    return False


def _process_comment_thread(
    youtube,
    thread: dict,
    channel_id: Optional[str],
    video_id: str,
    video_title: str,
    video_context: str,
    dry_run: bool,
    seen_comment_ids: set,
) -> Optional[dict]:
    """Evaluate a single comment thread and post/dry-run a reply if appropriate."""
    snippet = thread.get("snippet", {})
    top_wrapper = snippet.get("topLevelComment", {})
    comment_id = top_wrapper.get("id")
    top_comment = top_wrapper.get("snippet", {})

    if not comment_id or comment_id in seen_comment_ids:
        return None
    seen_comment_ids.add(comment_id)

    comment_text = top_comment.get("textDisplay", "") or top_comment.get("textOriginal", "")
    author = top_comment.get("authorDisplayName", "Someone")
    author_channel = top_comment.get("authorChannelId", {}).get("value", "")

    # Skip our own comments
    if channel_id and author_channel == channel_id:
        logger.info(f"⏭️  Skipping own comment by {author}")
        return None

    # Skip spam or empty noise
    if _is_spam(comment_text):
        return None

    # Skip threads we already replied to
    if _has_channel_replied(youtube, thread, channel_id):
        logger.info(f"⏭️  Already replied to {author}: '{comment_text[:40]}...'")
        return None

    logger.info(f"💬 [{video_id}] {author}: '{comment_text[:80]}'")
    reply_text = _generate_relevant_reply(
        comment_text=comment_text,
        video_title=video_title,
        video_context=video_context,
        author=author,
    )
    if not reply_text:
        return {
            "video_id": video_id,
            "video_title": video_title,
            "comment_id": comment_id,
            "author": author,
            "comment": comment_text,
            "reply": None,
            "posted": False,
            "error": "Failed to generate relevant reply via LLM",
        }

    if dry_run:
        logger.info(f"[DRY RUN] Would reply → {reply_text}")
        return {
            "video_id": video_id,
            "video_title": video_title,
            "comment_id": comment_id,
            "author": author,
            "comment": comment_text,
            "reply": reply_text,
            "posted": False,
            "dry_run": True,
        }

    try:
        youtube.comments().insert(
            part="snippet",
            body={
                "snippet": {
                    "parentId": comment_id,
                    "textOriginal": reply_text,
                }
            },
        ).execute()

        logger.info(f"✅ Replied to {author}: {reply_text}")
        delay = random.uniform(2.0, 5.0)
        logger.info(f"⏳ Waiting {delay:.1f}s before next reply...")
        time.sleep(delay)

        return {
            "video_id": video_id,
            "video_title": video_title,
            "comment_id": comment_id,
            "author": author,
            "comment": comment_text,
            "reply": reply_text,
            "posted": True,
        }
    except HttpError as e:
        logger.error(f"❌ Failed to reply to {author}: {e}")
        return {
            "video_id": video_id,
            "video_title": video_title,
            "comment_id": comment_id,
            "author": author,
            "comment": comment_text,
            "reply": reply_text,
            "posted": False,
            "error": str(e),
        }


def fetch_and_reply_comments(
    youtube,
    video_id: str,
    topic: str = "BTS",
    dry_run: bool = False,
    video_description: str = "",
    max_replies: int = DEFAULT_MAX_REPLIES_PER_VIDEO,
    channel_id: Optional[str] = None,
) -> List[dict]:
    """
    Fetch comments on video_id, skip already-replied/spam ones,
    generate relevant replies grounded in the video's title/description, and post them.
    """
    logger.info(f"📺 Processing comments for video: {video_id}")
    results: List[dict] = []
    replied_count = 0
    seen_comment_ids: set = set()

    if channel_id is None:
        channel_id, _ = _get_channel_info(youtube)
        if channel_id:
            logger.info(f"Channel ID: {channel_id}")

    # Fetch actual video title/description if not provided
    video_title = topic
    video_context = video_description
    if not video_description or topic in ("BTS", "BTS updates and highlights"):
        meta_map = _fetch_video_metadata_map(youtube, [video_id])
        if video_id in meta_map:
            video_title = meta_map[video_id]["title"] or video_title
            video_context = meta_map[video_id]["description"] or video_context

    try:
        response = youtube.commentThreads().list(
            part="snippet,replies",
            videoId=video_id,
            maxResults=min(100, max_replies * 5),
            order="time",
            textFormat="plainText",
        ).execute()
    except HttpError as e:
        if "commentsDisabled" in str(e):
            logger.warning(f"Comments disabled on video {video_id}.")
        else:
            logger.error(f"Failed to fetch comments for {video_id}: {e}")
        return results

    threads = response.get("items", [])
    logger.info(f"Found {len(threads)} comment thread(s) on {video_id}.")

    for thread in threads:
        if replied_count >= max_replies:
            logger.info(f"Reached max replies ({max_replies}) for {video_id}, stopping.")
            break

        outcome = _process_comment_thread(
            youtube=youtube,
            thread=thread,
            channel_id=channel_id,
            video_id=video_id,
            video_title=video_title,
            video_context=video_context,
            dry_run=dry_run,
            seen_comment_ids=seen_comment_ids,
        )
        if outcome is not None:
            results.append(outcome)
            if outcome.get("posted") or outcome.get("dry_run"):
                replied_count += 1

    logger.info(f"💜 Finished {video_id}: {replied_count} reply/replies processed.")
    return results


def scan_channel_and_reply(
    youtube,
    channel_id: str,
    uploads_playlist_id: Optional[str] = None,
    max_replies: int = DEFAULT_MAX_REPLIES_PER_RUN,
    dry_run: bool = False,
) -> List[dict]:
    """
    Scan all recent comments across the entire channel (any video: Shorts or long-form)
    using `allThreadsRelatedToChannelId`, then fall back to recent uploads if needed.
    """
    logger.info(f"🔍 Scanning all recent comments across channel {channel_id}...")
    results: List[dict] = []
    replied_count = 0
    seen_comment_ids: set = set()

    # 1. Fetch recent comment threads across ANY video on the channel (1 quota unit)
    all_threads: List[dict] = []
    try:
        page_token = None
        for _ in range(3):  # Up to 300 most recent threads across the channel
            kwargs: Dict[str, Any] = {
                "part": "snippet,replies",
                "allThreadsRelatedToChannelId": channel_id,
                "maxResults": 100,
                "order": "time",
                "textFormat": "plainText",
            }
            if page_token:
                kwargs["pageToken"] = page_token
            resp = youtube.commentThreads().list(**kwargs).execute()
            items = resp.get("items", [])
            all_threads.extend(items)
            page_token = resp.get("nextPageToken")
            if not page_token or len(items) < 100:
                break
        logger.info(f"Fetched {len(all_threads)} channel-wide comment thread(s).")
    except HttpError as e:
        logger.warning(f"Channel-wide commentThreads query failed ({e}); will scan recent uploads.")

    if all_threads:
        # Batch-fetch video titles & descriptions so every reply matches its exact video
        video_ids = [
            t.get("snippet", {}).get("videoId", "")
            for t in all_threads
            if t.get("snippet", {}).get("videoId")
        ]
        meta_map = _fetch_video_metadata_map(youtube, video_ids)

        for thread in all_threads:
            if replied_count >= max_replies:
                logger.info(f"Reached max replies per run ({max_replies}), stopping.")
                break

            vid = thread.get("snippet", {}).get("videoId", "")
            meta = meta_map.get(vid, {})
            video_title = meta.get("title", "BTS Spotlight")
            video_context = meta.get("description", "")

            outcome = _process_comment_thread(
                youtube=youtube,
                thread=thread,
                channel_id=channel_id,
                video_id=vid or "channel",
                video_title=video_title,
                video_context=video_context,
                dry_run=dry_run,
                seen_comment_ids=seen_comment_ids,
            )
            if outcome is not None:
                results.append(outcome)
                if outcome.get("posted") or outcome.get("dry_run"):
                    replied_count += 1

    # 2. If still under quota/limit and we have uploads playlist, also check recent uploads
    if replied_count < max_replies and uploads_playlist_id and not all_threads:
        recent_vids = _get_recent_video_ids_from_uploads(
            youtube, uploads_playlist_id, DEFAULT_MAX_VIDEOS_TO_SCAN
        )
        logger.info(f"Fallback scanning {len(recent_vids)} recent uploaded video(s)...")
        meta_map = _fetch_video_metadata_map(youtube, recent_vids)
        for vid in recent_vids:
            if replied_count >= max_replies:
                break
            meta = meta_map.get(vid, {})
            vid_results = fetch_and_reply_comments(
                youtube=youtube,
                video_id=vid,
                topic=meta.get("title", "BTS Spotlight"),
                video_description=meta.get("description", ""),
                dry_run=dry_run,
                max_replies=max_replies - replied_count,
                channel_id=channel_id,
            )
            results.extend(vid_results)
            replied_count += sum(1 for r in vid_results if r.get("posted") or r.get("dry_run"))

    return results


# ── CLI ────────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Auto-reply to YouTube comments across all channel content."
    )
    parser.add_argument("--video-id", default=None, help="Specific YouTube video ID to reply to")
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Read video ID from output/upload_result.json (falls back to --channel-scan)",
    )
    parser.add_argument(
        "--channel-scan",
        action="store_true",
        help="Scan all recent comments across the entire channel (default if no --video-id)",
    )
    parser.add_argument("--max-replies", type=int, default=DEFAULT_MAX_REPLIES_PER_RUN,
                        help="Maximum number of replies to post per run")
    parser.add_argument("--output", default="output/", help="Output directory")
    parser.add_argument("--dry-run", action="store_true",
                        help="Generate replies but don't post them")
    args = parser.parse_args()

    youtube = _get_youtube_service()
    if youtube is None:
        logger.error("No valid YouTube credentials (YOUTUBE_CREDENTIALS_JSON) — cannot fetch comments.")
        sys.exit(0 if args.dry_run else 1)

    channel_id, uploads_playlist_id = _get_channel_info(youtube)
    if not channel_id:
        logger.error("Could not authenticate/fetch channel ID. Check YOUTUBE_CREDENTIALS_JSON expiry or scopes.")
        sys.exit(0 if args.dry_run else 1)

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    all_results: List[dict] = []
    target_video_id = (args.video_id or "").strip()

    if not target_video_id and args.auto:
        result_file = output_dir / "upload_result.json"
        if result_file.exists():
            with open(result_file, encoding="utf-8") as f:
                upload_result = json.load(f)
            vid = upload_result.get("video_id", "")
            if vid and vid not in ("DRY_RUN_NO_UPLOAD", "NO_CREDENTIALS"):
                target_video_id = vid
                logger.info(f"Loaded video ID from upload_result.json: {vid}")
            else:
                logger.warning(f"upload_result.json has no valid video ID ('{vid}') — falling back to channel scan.")
        else:
            logger.warning("upload_result.json not found — falling back to channel scan.")

    if target_video_id:
        all_results = fetch_and_reply_comments(
            youtube=youtube,
            video_id=target_video_id,
            dry_run=args.dry_run,
            max_replies=args.max_replies,
            channel_id=channel_id,
        )
    else:
        all_results = scan_channel_and_reply(
            youtube=youtube,
            channel_id=channel_id,
            uploads_playlist_id=uploads_playlist_id,
            max_replies=args.max_replies,
            dry_run=args.dry_run,
        )

    out_path = output_dir / "comment_replies.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    total_posted = sum(1 for r in all_results if r.get("posted"))
    total_dry = sum(1 for r in all_results if r.get("dry_run"))
    total_errors = sum(1 for r in all_results if r.get("error"))
    logger.info(
        f"\n💜 Summary: {total_posted} replies posted, {total_dry} dry-run, "
        f"{total_errors} error(s), {len(all_results)} total processed"
    )
    logger.info(f"Reply log saved → {out_path}")

    # Fail the workflow if every attempted reply errored out (e.g., all LLM keys invalid/missing)
    if all_results and total_posted == 0 and total_dry == 0 and total_errors > 0:
        logger.error("All comment reply attempts failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()

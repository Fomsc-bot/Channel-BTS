"""
performance_agent.py — Agent 2: Post-Publish Performance & Autonomous Action Agent.

Monitors uploaded YouTube videos using 100% free APIs (YouTube Data API v3 +
YouTube Analytics API v2 when authorized), analyzes performance against channel
benchmarks, and autonomously executes optimization actions via free-tier LLMs
(Groq + Gemini fallback) and deterministic growth rules:
  - Live-update underperforming titles, descriptions, and tags on YouTube
  - Refresh thumbnails when supported and CTR/velocity lags
  - Post engaging host/pinned-style discussion comments
  - Reply warmly to unreplied ARMY fan comments
  - Promote viral topics & hook/title patterns into `data/channel_strategy.json`
  - Deprioritize weak patterns & tune TTS voice/pacing for future videos
  - Queue & trigger follow-up Shorts via GitHub Actions API when a video goes viral
  - Safely unlist/private broken videos if severe defects are detected

Zero paid services required.
"""

import argparse
import base64
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from src.agents.llm_client import call_free_llm_json, has_any_llm_key
from src.agents.strategy_store import (
    DEFAULT_STRATEGY_PATH,
    has_recent_action,
    load_strategy,
    record_action,
    save_strategy,
)

logger = logging.getLogger("agents.performance")

TOKEN_URI = "https://oauth2.googleapis.com/token"
MAX_ACTIONS_PER_RUN = 12


def _load_youtube_credentials() -> Optional[Credentials]:
    creds_b64 = os.environ.get("YOUTUBE_CREDENTIALS_JSON", "").strip()
    if not creds_b64:
        return None
    try:
        decoded = base64.b64decode(creds_b64).decode("utf-8")
        creds_data = json.loads(decoded)
    except Exception as exc:
        logger.error("Failed to decode YOUTUBE_CREDENTIALS_JSON: %s", exc)
        return None

    if "refresh_token" in creds_data:
        inner = creds_data
    elif "installed" in creds_data:
        inner = dict(creds_data["installed"])
        inner["refresh_token"] = creds_data.get("refresh_token", inner.get("refresh_token"))
    elif "web" in creds_data:
        inner = dict(creds_data["web"])
        inner["refresh_token"] = creds_data.get("refresh_token", inner.get("refresh_token"))
    else:
        return None

    if not inner.get("refresh_token"):
        return None

    return Credentials(
        token=inner.get("access_token"),
        refresh_token=inner["refresh_token"],
        client_id=inner.get("client_id"),
        client_secret=inner.get("client_secret"),
        token_uri=inner.get("token_uri", TOKEN_URI),
    )


def _parse_iso_duration_seconds(iso_dur: str) -> int:
    match = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", iso_dur or "")
    if not match:
        return 0
    h, m, s = (int(g or 0) for g in match.groups())
    return h * 3600 + m * 60 + s


def _hours_since(published_at: str) -> float:
    if not published_at:
        return 24.0
    try:
        dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.25, (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0)
    except ValueError:
        return 24.0


class PerformanceAgent:
    """
    Autonomous YouTube Performance Monitor & Growth Action Executor.
    """

    def __init__(
        self,
        dry_run: bool = False,
        strategy_path: Path = DEFAULT_STRATEGY_PATH,
        max_videos: int = 12,
    ):
        self.dry_run = dry_run
        self.strategy_path = strategy_path
        self.max_videos = max_videos
        self.strategy = load_strategy(strategy_path)
        self.creds = _load_youtube_credentials()
        self.youtube = build("youtube", "v3", credentials=self.creds) if self.creds else None
        self.analytics = None
        if self.creds:
            try:
                self.analytics = build("youtubeAnalytics", "v2", credentials=self.creds)
            except Exception:
                self.analytics = None

    # ── 1. Collect Channel & Video Metrics (Free APIs) ────────────────────────
    def fetch_metrics(self, target_video_ids: Optional[list[str]] = None) -> dict[str, Any]:
        """Fetch recent channel videos, Data API stats, comment signals, and Analytics metrics."""
        if self.youtube is None:
            logger.warning("YOUTUBE_CREDENTIALS_JSON missing; returning empty metrics snapshot.")
            return {"channel": {}, "videos": [], "analytics_enabled": False}

        ch_resp = self.youtube.channels().list(
            part="snippet,statistics,contentDetails",
            mine=True,
        ).execute()
        ch_items = ch_resp.get("items", [])
        if not ch_items:
            return {"channel": {}, "videos": [], "analytics_enabled": False}

        ch = ch_items[0]
        channel_id = ch["id"]
        uploads_playlist = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
        channel_info = {
            "channel_id": channel_id,
            "title": ch.get("snippet", {}).get("title", ""),
            "subscribers": int(ch.get("statistics", {}).get("subscriberCount", 0) or 0),
            "total_views": int(ch.get("statistics", {}).get("viewCount", 0) or 0),
            "video_count": int(ch.get("statistics", {}).get("videoCount", 0) or 0),
        }

        video_ids = list(dict.fromkeys(v for v in (target_video_ids or []) if v))
        if not video_ids and uploads_playlist:
            pl_resp = self.youtube.playlistItems().list(
                part="contentDetails",
                playlistId=uploads_playlist,
                maxResults=min(50, self.max_videos),
            ).execute()
            video_ids = [
                item["contentDetails"]["videoId"]
                for item in pl_resp.get("items", [])
                if item.get("contentDetails", {}).get("videoId")
            ]

        if not video_ids:
            return {"channel": channel_info, "videos": [], "analytics_enabled": False}

        vid_resp = self.youtube.videos().list(
            part="snippet,statistics,contentDetails,status",
            id=",".join(video_ids[:50]),
        ).execute()

        analytics_by_video, analytics_enabled = self._fetch_analytics_metrics(video_ids[:50])

        videos: list[dict[str, Any]] = []
        for item in vid_resp.get("items", []):
            vid = item["id"]
            snippet = item.get("snippet", {})
            stats = item.get("statistics", {})
            status = item.get("status", {})
            duration_s = _parse_iso_duration_seconds(item.get("contentDetails", {}).get("duration", ""))
            views = int(stats.get("viewCount", 0) or 0)
            likes = int(stats.get("likeCount", 0) or 0)
            comments = int(stats.get("commentCount", 0) or 0)
            age_h = _hours_since(snippet.get("publishedAt", ""))
            velocity = round(views / age_h, 2)
            engagement_rate = round((likes + comments) / max(1, views), 4)

            comment_signals = self._fetch_comment_signals(vid, channel_id)
            record = {
                "video_id": vid,
                "url": f"https://www.youtube.com/shorts/{vid}" if duration_s <= 65 else f"https://www.youtube.com/watch?v={vid}",
                "is_short": duration_s <= 65,
                "duration_seconds": duration_s,
                "published_at": snippet.get("publishedAt", ""),
                "age_hours": round(age_h, 2),
                "title": snippet.get("title", ""),
                "description": snippet.get("description", ""),
                "tags": snippet.get("tags", []),
                "category_id": snippet.get("categoryId", "10"),
                "privacy_status": status.get("privacyStatus", "public"),
                "views": views,
                "likes": likes,
                "comments": comments,
                "views_per_hour": velocity,
                "engagement_rate": engagement_rate,
                "analytics": analytics_by_video.get(vid, {}),
                "comment_signals": comment_signals,
            }
            videos.append(record)

        self._classify_videos(videos)
        return {
            "channel": channel_info,
            "videos": videos,
            "analytics_enabled": analytics_enabled,
        }

    def _fetch_analytics_metrics(self, video_ids: list[str]) -> tuple[dict[str, dict[str, Any]], bool]:
        """Fetch retention & subscriber conversion via YouTube Analytics API v2 (free)."""
        if self.analytics is None or not video_ids:
            return {}, False
        end_date = datetime.now(timezone.utc).date().isoformat()
        start_date = (datetime.now(timezone.utc).date() - timedelta(days=30)).isoformat()
        try:
            resp = self.analytics.reports().query(
                ids="channel==MINE",
                startDate=start_date,
                endDate=end_date,
                metrics="views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,subscribersGained",
                dimensions="video",
                filters="video==" + ",".join(video_ids),
            ).execute()
            headers = [col["name"] for col in resp.get("columnHeaders", [])]
            by_video: dict[str, dict[str, Any]] = {}
            for row in resp.get("rows", []):
                mapped = dict(zip(headers, row))
                vid = mapped.pop("video", None)
                if vid:
                    by_video[vid] = mapped
            logger.info("YouTube Analytics API v2 returned metrics for %d video(s).", len(by_video))
            return by_video, True
        except HttpError as exc:
            if exc.resp.status in (401, 403):
                logger.info(
                    "YouTube Analytics scope not granted on current token (using Data API v3 + velocity signals). "
                    "Re-run scripts/reauth_youtube.py to enable retention & subscriber metrics."
                )
            else:
                logger.warning("YouTube Analytics query failed: %s", exc)
            return {}, False
        except Exception as exc:
            logger.warning("YouTube Analytics unavailable: %s", exc)
            return {}, False

    def _fetch_comment_signals(self, video_id: str, channel_id: str) -> dict[str, Any]:
        """Check whether the channel commented and whether unreplied fan comments exist."""
        if self.youtube is None:
            return {"host_commented": False, "unreplied_count": 0, "sample_comments": []}
        try:
            resp = self.youtube.commentThreads().list(
                part="snippet,replies",
                videoId=video_id,
                maxResults=20,
                order="relevance",
                textFormat="plainText",
            ).execute()
        except HttpError:
            return {"host_commented": False, "unreplied_count": 0, "sample_comments": []}

        host_commented = False
        unreplied = 0
        samples: list[str] = []

        for thread in resp.get("items", []):
            top = thread["snippet"]["topLevelComment"]["snippet"]
            author_ch = top.get("authorChannelId", {}).get("value", "")
            text = (top.get("textDisplay") or "").strip()
            if author_ch == channel_id:
                host_commented = True
                continue
            if text and len(samples) < 5:
                samples.append(text[:160])

            replies = thread.get("replies", {}).get("comments", [])
            replied_by_host = any(
                r.get("snippet", {}).get("authorChannelId", {}).get("value", "") == channel_id
                for r in replies
            )
            if not replied_by_host and len(text) >= 15:
                unreplied += 1

        return {
            "host_commented": host_commented,
            "unreplied_count": unreplied,
            "sample_comments": samples,
        }

    def _classify_videos(self, videos: list[dict[str, Any]]) -> None:
        """Compute channel benchmarks and classify each video's performance tier."""
        if not videos:
            return

        mature = [v for v in videos if v["age_hours"] >= 4.0] or videos
        avg_views = sum(v["views"] for v in mature) / len(mature)
        avg_likes = sum(v["likes"] for v in mature) / len(mature)
        avg_comments = sum(v["comments"] for v in mature) / len(mature)
        avg_velocity = sum(v["views_per_hour"] for v in mature) / len(mature)
        avg_eng = sum(v["engagement_rate"] for v in mature) / len(mature)

        self.strategy["channel_benchmarks"] = {
            "avg_views": round(avg_views, 2),
            "avg_likes": round(avg_likes, 2),
            "avg_comments": round(avg_comments, 2),
            "avg_engagement_rate": round(avg_eng, 4),
            "avg_view_velocity_per_hour": round(avg_velocity, 2),
            "videos_analyzed": len(videos),
        }

        for v in videos:
            if v["age_hours"] < 3.0 and v["views"] < max(50.0, avg_views * 0.5):
                v["performance_tier"] = "too_new"
            elif v["views_per_hour"] >= max(25.0, avg_velocity * 1.75) or v["views"] >= max(500.0, avg_views * 2.0):
                v["performance_tier"] = "viral"
            elif v["views_per_hour"] >= max(5.0, avg_velocity * 1.15) and v["engagement_rate"] >= avg_eng * 0.9:
                v["performance_tier"] = "above_average"
            elif v["age_hours"] >= 6.0 and (
                v["views_per_hour"] < max(2.0, avg_velocity * 0.55)
                or (v["views"] >= 20 and v["engagement_rate"] < avg_eng * 0.5)
            ):
                v["performance_tier"] = "underperforming"
            else:
                v["performance_tier"] = "average"

    # ── 2. Autonomous Decision Planning (Free LLM + Deterministic Rules) ──────
    def plan_actions(self, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        """Decide which concrete actions to take based on video performance & cooldowns."""
        videos = snapshot.get("videos", [])
        if not videos:
            return []

        planned: list[dict[str, Any]] = []
        if has_any_llm_key():
            planned = self._plan_actions_with_llm(snapshot)

        # Supplement with deterministic growth safeguards so vital actions always fire
        deterministic = self._plan_deterministic_actions(videos)
        seen_keys = {(a.get("action"), a.get("video_id")) for a in planned}
        for act in deterministic:
            key = (act.get("action"), act.get("video_id"))
            if key not in seen_keys:
                planned.append(act)
                seen_keys.add(key)

        return planned[:MAX_ACTIONS_PER_RUN]

    def _plan_actions_with_llm(self, snapshot: dict[str, Any]) -> list[dict[str, Any]]:
        compact_videos = [
            {
                "video_id": v["video_id"],
                "title": v["title"],
                "is_short": v["is_short"],
                "age_hours": v["age_hours"],
                "views": v["views"],
                "likes": v["likes"],
                "comments": v["comments"],
                "views_per_hour": v["views_per_hour"],
                "engagement_rate": v["engagement_rate"],
                "performance_tier": v.get("performance_tier"),
                "analytics": v.get("analytics", {}),
                "host_commented": v["comment_signals"]["host_commented"],
                "unreplied_comments": v["comment_signals"]["unreplied_count"],
                "sample_comments": v["comment_signals"]["sample_comments"][:3],
            }
            for v in snapshot.get("videos", [])[:10]
        ]

        system_prompt = """You are an autonomous YouTube Growth Agent for a BTS fan channel.
Analyze video performance against channel benchmarks and choose concrete actions to maximize viral reach, CTR, watch time, and subscriber growth.

Available actions:
1. "update_video_metadata": Rewrite title/tags/description on YouTube for underperforming videos (age_hours >= 6). Params: {"new_title": "<=60 chars for shorts, <=90 for longform, must include BTS/member>", "extra_tags": ["..."]}.
2. "post_engagement_comment": Post a warm, specific ARMY discussion question comment on a video where host_commented is false. Params: {"comment_text": "..."}.
3. "reply_to_comments": Reply to unreplied fan comments when unreplied_comments > 0. Params: {}.
4. "promote_viral_topic": Save a viral/above_average video's winning hook/title/topic into channel strategy so future videos replicate its success. Params: {"topic": "...", "hook_style": "...", "title_pattern": "..."}.
5. "deprioritize_weak_pattern": Record a low-performing video's weak pattern so future scripts avoid it. Params: {"pattern": "..."}.
6. "trigger_followup_short": For a "viral" video, queue a follow-up angle and trigger a follow-up Short. Params: {"followup_topic": "..."}.
7. "refresh_video_thumbnail": For non-Short or underperforming videos needing a CTR boost. Params: {"headline": "..."}.
8. "tune_audio_and_pacing": Adjust channel audio/word-count strategy if retention/engagement signals indicate pacing changes. Params: {"voice_rate": "+8%", "note": "..."}.

Only recommend actions directly justified by the metrics. Never hide/delete videos unless clearly broken (0 views after 72h & broken metadata).
Return JSON: {"actions": [{"action": "...", "video_id": "...", "reason": "...", "params": {...}}]}."""

        user_prompt = json.dumps({
            "channel": snapshot.get("channel", {}),
            "benchmarks": self.strategy.get("channel_benchmarks", {}),
            "videos": compact_videos,
        }, ensure_ascii=False)

        try:
            res = call_free_llm_json(system_prompt, user_prompt, temperature=0.35, max_tokens=1600)
            raw_actions = res.get("actions", [])
            if isinstance(raw_actions, list):
                valid = [
                    a for a in raw_actions
                    if isinstance(a, dict) and a.get("action") in ACTION_REGISTRY
                ]
                logger.info("LLM Performance Brain proposed %d action(s).", len(valid))
                return valid
        except Exception as exc:
            logger.warning("LLM action planning failed (%s); using deterministic rules.", exc)
        return []

    def _plan_deterministic_actions(self, videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
        actions: list[dict[str, Any]] = []
        for v in videos:
            vid = v["video_id"]
            tier = v.get("performance_tier", "average")
            signals = v.get("comment_signals", {})

            if not signals.get("host_commented") and not has_recent_action(self.strategy, vid, "post_engagement_comment", 720):
                actions.append({
                    "action": "post_engagement_comment",
                    "video_id": vid,
                    "reason": "Boost early engagement signals by starting a fan discussion thread.",
                    "params": {},
                })

            if signals.get("unreplied_count", 0) > 0 and not has_recent_action(self.strategy, vid, "reply_to_comments", 12):
                actions.append({
                    "action": "reply_to_comments",
                    "video_id": vid,
                    "reason": f"{signals['unreplied_count']} unreplied fan comment(s) waiting.",
                    "params": {},
                })

            if tier == "underperforming" and v["age_hours"] >= 6.0 and not has_recent_action(self.strategy, vid, "update_video_metadata", 48):
                actions.append({
                    "action": "update_video_metadata",
                    "video_id": vid,
                    "reason": f"Underperforming velocity ({v['views_per_hour']} views/hr); refresh title & SEO tags.",
                    "params": {},
                })

            if tier == "underperforming" and v["age_hours"] >= 24.0 and not has_recent_action(self.strategy, vid, "deprioritize_weak_pattern", 168):
                actions.append({
                    "action": "deprioritize_weak_pattern",
                    "video_id": vid,
                    "reason": "Record underperforming title/topic pattern to avoid repeating.",
                    "params": {"pattern": f"Low velocity on title style: {v['title'][:60]}"},
                })

            if tier in {"viral", "above_average"} and not has_recent_action(self.strategy, vid, "promote_viral_topic", 168):
                actions.append({
                    "action": "promote_viral_topic",
                    "video_id": vid,
                    "reason": f"Outperforming channel average ({v['views']} views, {v['views_per_hour']} views/hr).",
                    "params": {"topic": v["title"]},
                })

            if tier == "viral" and not has_recent_action(self.strategy, vid, "trigger_followup_short", 24):
                actions.append({
                    "action": "trigger_followup_short",
                    "video_id": vid,
                    "reason": "Video is going viral; queue a follow-up Short to capture trend momentum.",
                    "params": {"followup_topic": f"Follow-up reaction & deeper facts on: {v['title']}"},
                })

        return actions

    # ── 3. Action Implementations ─────────────────────────────────────────────
    def execute_actions(
        self,
        actions: list[dict[str, Any]],
        snapshot: dict[str, Any],
    ) -> list[dict[str, Any]]:
        videos_by_id = {v["video_id"]: v for v in snapshot.get("videos", [])}
        results: list[dict[str, Any]] = []

        for spec in actions:
            action_name = spec.get("action", "")
            video_id = spec.get("video_id", "channel")
            reason = spec.get("reason", "")
            params = spec.get("params") or {}
            handler = ACTION_REGISTRY.get(action_name)
            if handler is None:
                continue

            cooldown = ACTION_COOLDOWNS_HOURS.get(action_name, 24.0)
            if video_id and has_recent_action(self.strategy, video_id, action_name, cooldown):
                logger.info("Skipping %s on %s (within %.0fh cooldown).", action_name, video_id, cooldown)
                continue

            video = videos_by_id.get(video_id)
            try:
                outcome = handler(self, video_id, video, params)
                success = bool(outcome.get("success", True))
                entry = {
                    "action": action_name,
                    "video_id": video_id,
                    "reason": reason,
                    "dry_run": self.dry_run,
                    **outcome,
                }
                results.append(entry)
                if not self.dry_run:
                    record_action(self.strategy, video_id or "channel", action_name, reason, success, outcome)
            except Exception as exc:
                logger.error("Action %s on %s failed: %s", action_name, video_id, exc)
                entry = {
                    "action": action_name,
                    "video_id": video_id,
                    "reason": reason,
                    "success": False,
                    "error": str(exc),
                }
                results.append(entry)
                if not self.dry_run:
                    record_action(self.strategy, video_id or "channel", action_name, reason, False, {"error": str(exc)})

        if not self.dry_run:
            save_strategy(self.strategy, self.strategy_path)
        return results

    def _act_update_video_metadata(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        if not video:
            return {"success": False, "message": "Video metadata not found in snapshot."}

        max_len = 60 if video.get("is_short", True) else 90
        new_title = (params.get("new_title") or "").strip()
        extra_tags = [t.strip() for t in (params.get("extra_tags") or []) if isinstance(t, str) and t.strip()]

        if (not new_title or new_title == video["title"]) and has_any_llm_key():
            try:
                res = call_free_llm_json(
                    (
                        "You are a YouTube CTR optimization expert for a BTS channel. "
                        f"Rewrite the title to maximize curiosity & CTR (<= {max_len} chars, must mention BTS or the member, accurate to description). "
                        "Also suggest 5 high-intent search tags. Return JSON: {\"title\": \"...\", \"tags\": [\"...\"]}."
                    ),
                    f"Old title: {video['title']}\nDescription: {video.get('description', '')[:400]}",
                    temperature=0.55,
                    max_tokens=300,
                )
                new_title = (res.get("title") or "").strip()
                if isinstance(res.get("tags"), list):
                    extra_tags.extend(str(t).strip() for t in res["tags"] if str(t).strip())
            except Exception as exc:
                logger.warning("Metadata rewrite LLM call failed: %s", exc)

        if not new_title:
            return {"success": False, "message": "No improved title generated."}

        new_title = re.sub(r"\s+", " ", new_title)[:max_len].strip()
        if not re.search(r"\b(BTS|RM|Jin|Suga|J-?Hope|Jimin|V|Jungkook|Bangtan)\b", new_title, re.I):
            suffix = " | BTS"
            new_title = new_title[: max_len - len(suffix)].rstrip(" -|") + suffix

        merged_tags = list(dict.fromkeys([*extra_tags, *(video.get("tags") or []), "BTS", "BTS ARMY", "Kpop"]))[:15]
        if self.dry_run or self.youtube is None:
            return {"success": True, "old_title": video["title"], "new_title": new_title, "tags": merged_tags, "applied": False}

        self.youtube.videos().update(
            part="snippet",
            body={
                "id": video_id,
                "snippet": {
                    "title": new_title,
                    "description": video.get("description", ""),
                    "tags": merged_tags,
                    "categoryId": video.get("category_id", "10"),
                },
            },
        ).execute()
        logger.info("Updated YouTube metadata for %s -> '%s'", video_id, new_title)
        return {"success": True, "old_title": video["title"], "new_title": new_title, "applied": True}

    def _act_post_engagement_comment(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        comment_text = (params.get("comment_text") or "").strip()
        title = video["title"] if video else "this BTS story"

        if not comment_text and has_any_llm_key():
            try:
                res = call_free_llm_json(
                    "Write 1 short, warm, engaging ARMY question comment (max 22 words, 1 emoji max) to pin under a BTS YouTube video to spark replies. Return JSON: {\"comment\": \"...\"}.",
                    f"Video title: {title}",
                    temperature=0.7,
                    max_tokens=120,
                )
                comment_text = (res.get("comment") or "").strip()
            except Exception:
                pass

        if not comment_text:
            comment_text = "Which BTS member's moment stood out to you most here? Drop your thoughts ARMY! 💜"

        if self.dry_run or self.youtube is None:
            return {"success": True, "comment": comment_text, "applied": False}

        self.youtube.commentThreads().insert(
            part="snippet",
            body={
                "snippet": {
                    "videoId": video_id,
                    "topLevelComment": {"snippet": {"textOriginal": comment_text}},
                }
            },
        ).execute()
        logger.info("Posted engagement comment on %s", video_id)
        return {"success": True, "comment": comment_text, "applied": True}

    def _act_reply_to_comments(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        from src.reply_comments import fetch_and_reply_comments

        topic = video["title"] if video else "BTS"
        if self.youtube is None:
            return {"success": False, "message": "YouTube service unavailable."}
        replies = fetch_and_reply_comments(
            youtube=self.youtube,
            video_id=video_id,
            topic=topic,
            dry_run=self.dry_run,
        )
        return {"success": True, "replies_count": len(replies), "applied": not self.dry_run}

    def _act_refresh_thumbnail(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        if not video:
            return {"success": False, "message": "Video not found."}
        if video.get("is_short", True):
            # YouTube Data API restricts custom thumbnail updates on most Shorts after upload
            return {"success": False, "message": "Skipped thumbnail update for Short (API supports long-form custom thumbnails best)."}

        from PIL import Image, ImageDraw, ImageFont

        headline = (params.get("headline") or video["title"])[:36].upper()
        thumb_path = Path("output") / f"thumb_refresh_{video_id}.jpg"
        thumb_path.parent.mkdir(parents=True, exist_ok=True)
        img = Image.new("RGB", (1280, 720), (24, 10, 42))
        draw = ImageDraw.Draw(img)
        draw.rectangle([30, 30, 1250, 690], outline=(244, 208, 63), width=8)
        font = ImageFont.load_default()
        draw.text((640, 360), headline, fill=(255, 255, 255), font=font, anchor="mm")
        img.save(thumb_path, "JPEG", quality=92)

        if self.dry_run or self.youtube is None:
            return {"success": True, "thumbnail_path": str(thumb_path), "applied": False}

        self.youtube.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg"),
        ).execute()
        return {"success": True, "thumbnail_path": str(thumb_path), "applied": True}

    def _act_promote_viral_topic(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        topic = (params.get("topic") or (video["title"] if video else "")).strip()
        if not topic:
            return {"success": False, "message": "No topic provided."}

        if not self.dry_run:
            top_list = self.strategy.setdefault("top_performing_videos", [])
            if not any(item.get("video_id") == video_id for item in top_list):
                top_list.insert(0, {
                    "video_id": video_id,
                    "title": video["title"] if video else topic,
                    "views": video.get("views", 0) if video else 0,
                    "views_per_hour": video.get("views_per_hour", 0) if video else 0,
                    "engagement_rate": video.get("engagement_rate", 0) if video else 0,
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                })
            hook_style = (params.get("hook_style") or "").strip()
            if hook_style:
                hooks = self.strategy["content_preferences"].setdefault("preferred_hook_styles", [])
                if hook_style not in hooks:
                    hooks.insert(0, hook_style)
            title_pat = (params.get("title_pattern") or "").strip()
            if title_pat:
                pats = self.strategy["content_preferences"].setdefault("winning_title_patterns", [])
                if title_pat not in pats:
                    pats.insert(0, title_pat)

        return {"success": True, "promoted_topic": topic, "applied": not self.dry_run}

    def _act_deprioritize_weak_pattern(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        pattern = (params.get("pattern") or (video["title"] if video else "")).strip()
        if not pattern:
            return {"success": False, "message": "No pattern supplied."}
        if not self.dry_run:
            avoid = self.strategy["content_preferences"].setdefault("avoid_patterns", [])
            if pattern not in avoid:
                avoid.append(pattern)
            self.strategy.setdefault("underperforming_patterns", []).insert(0, {
                "video_id": video_id,
                "pattern": pattern,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            })
        return {"success": True, "deprioritized": pattern, "applied": not self.dry_run}

    def _act_tune_audio_and_pacing(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        rate = (params.get("voice_rate") or "").strip()
        if rate and re.match(r"^[+-]\d+%$", rate) and not self.dry_run:
            self.strategy["audio_preferences"]["voice_rate"] = rate
        return {"success": True, "voice_rate": rate or self.strategy["audio_preferences"]["voice_rate"], "applied": not self.dry_run}

    def _act_trigger_followup_short(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        topic = (params.get("followup_topic") or (f"Follow-up on: {video['title']}" if video else "BTS Viral Follow-up")).strip()
        if not self.dry_run:
            queue = self.strategy.setdefault("priority_topics", [])
            if not any(item.get("topic") == topic for item in queue if isinstance(item, dict)):
                queue.insert(0, {
                    "topic": topic,
                    "source_video_id": video_id,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "consumed": False,
                })

        dispatched = False
        gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
        gh_repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        gh_ref = os.environ.get("GITHUB_REF_NAME", "main").strip()
        if not self.dry_run and gh_token and gh_repo and os.environ.get("ALLOW_WORKFLOW_DISPATCH", "false").lower() == "true":
            url = f"https://api.github.com/repos/{gh_repo}/actions/workflows/daily_upload.yml/dispatches"
            resp = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {gh_token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"ref": gh_ref, "inputs": {"dry_run": "false", "topic": topic[:100]}},
                timeout=20,
            )
            dispatched = resp.status_code in (201, 204)
            if not dispatched:
                logger.warning("GitHub workflow_dispatch returned %s: %s", resp.status_code, resp.text[:200])

        return {"success": True, "queued_topic": topic, "workflow_dispatched": dispatched, "applied": not self.dry_run}

    def _act_set_video_privacy(
        self,
        video_id: str,
        video: Optional[dict[str, Any]],
        params: dict[str, Any],
    ) -> dict[str, Any]:
        target_status = params.get("privacy_status", "unlisted")
        if target_status not in {"unlisted", "private", "public"}:
            return {"success": False, "message": f"Invalid privacy status: {target_status}"}
        # Safety guardrail: never hide a video that already has meaningful views
        if video and video.get("views", 0) >= 50 and target_status != "public":
            return {"success": False, "message": "Refused to hide video with >= 50 views."}
        if self.dry_run or self.youtube is None:
            return {"success": True, "privacy_status": target_status, "applied": False}

        self.youtube.videos().update(
            part="status",
            body={"id": video_id, "status": {"privacyStatus": target_status}},
        ).execute()
        return {"success": True, "privacy_status": target_status, "applied": True}

    def run(
        self,
        target_video_ids: Optional[list[str]] = None,
        report_path: Path = Path("output/performance_report.json"),
    ) -> dict[str, Any]:
        """Full Performance Agent cycle: fetch metrics -> analyze -> plan -> execute -> persist."""
        snapshot = self.fetch_metrics(target_video_ids=target_video_ids)
        planned = self.plan_actions(snapshot)
        executed = self.execute_actions(planned, snapshot)

        report = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "dry_run": self.dry_run,
            "channel": snapshot.get("channel", {}),
            "analytics_enabled": snapshot.get("analytics_enabled", False),
            "videos_scanned": len(snapshot.get("videos", [])),
            "channel_benchmarks": self.strategy.get("channel_benchmarks", {}),
            "planned_actions": planned,
            "executed_actions": executed,
            "videos": [
                {
                    "video_id": v["video_id"],
                    "title": v["title"],
                    "views": v["views"],
                    "likes": v["likes"],
                    "comments": v["comments"],
                    "views_per_hour": v["views_per_hour"],
                    "engagement_rate": v["engagement_rate"],
                    "performance_tier": v.get("performance_tier"),
                    "analytics": v.get("analytics", {}),
                }
                for v in snapshot.get("videos", [])
            ],
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info(
            "PerformanceAgent completed: scanned=%d videos, executed=%d action(s) -> %s",
            report["videos_scanned"],
            len(executed),
            report_path,
        )
        return report


ACTION_REGISTRY = {
    "update_video_metadata": PerformanceAgent._act_update_video_metadata,
    "post_engagement_comment": PerformanceAgent._act_post_engagement_comment,
    "reply_to_comments": PerformanceAgent._act_reply_to_comments,
    "refresh_video_thumbnail": PerformanceAgent._act_refresh_thumbnail,
    "promote_viral_topic": PerformanceAgent._act_promote_viral_topic,
    "deprioritize_weak_pattern": PerformanceAgent._act_deprioritize_weak_pattern,
    "tune_audio_and_pacing": PerformanceAgent._act_tune_audio_and_pacing,
    "trigger_followup_short": PerformanceAgent._act_trigger_followup_short,
    "set_video_privacy_status": PerformanceAgent._act_set_video_privacy,
}

ACTION_COOLDOWNS_HOURS = {
    "update_video_metadata": 48.0,
    "post_engagement_comment": 720.0,
    "reply_to_comments": 6.0,
    "refresh_video_thumbnail": 48.0,
    "promote_viral_topic": 168.0,
    "deprioritize_weak_pattern": 168.0,
    "tune_audio_and_pacing": 72.0,
    "trigger_followup_short": 24.0,
    "set_video_privacy_status": 72.0,
}


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Autonomous Post-Publish YouTube Performance Agent")
    parser.add_argument("--video-id", default=None, help="Optional single YouTube video ID to inspect")
    parser.add_argument("--max-videos", type=int, default=12, help="Number of recent uploads to analyze")
    parser.add_argument("--output", default="output/performance_report.json", help="Report output path")
    parser.add_argument("--dry-run", action="store_true", help="Analyze & plan without mutating YouTube or strategy")
    args = parser.parse_args()

    agent = PerformanceAgent(dry_run=args.dry_run, max_videos=args.max_videos)
    target_ids = [args.video_id] if args.video_id else None
    report = agent.run(target_video_ids=target_ids, report_path=Path(args.output))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

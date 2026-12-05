"""
strategy_store.py — Persistent Channel Strategy & Feedback Loop Memory.

Stores channel benchmarks, winning hooks, priority topics, underperforming
patterns, voice/pacing preferences, and action history in `data/channel_strategy.json`
so Agent 2 (Performance Agent) continuously teaches Agent 1 (Pre-Publish Agent)
and the content generators without needing any paid database.
"""

import copy
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("agents.strategy_store")

DEFAULT_STRATEGY_PATH = Path("data/channel_strategy.json")

DEFAULT_STRATEGY: dict[str, Any] = {
    "version": 1,
    "updated_at": None,
    "channel_benchmarks": {
        "avg_views": 0.0,
        "avg_likes": 0.0,
        "avg_comments": 0.0,
        "avg_engagement_rate": 0.0,
        "avg_view_velocity_per_hour": 0.0,
        "videos_analyzed": 0,
    },
    "audio_preferences": {
        "preferred_voice": "en-US-AvaNeural",
        "fallback_voices": ["en-US-AndrewNeural", "en-US-JennyNeural"],
        "voice_rate": "+8%",
        "target_wpm_min": 135,
        "target_wpm_max": 190,
    },
    "content_preferences": {
        "shorts_min_words": 45,
        "shorts_max_words": 65,
        "preferred_hook_styles": [
            "Open on the most surprising concrete fact or number in the first 3 seconds",
            "Lead with the member name and specific achievement or moment",
        ],
        "winning_title_patterns": [
            "{Member/BTS}: {Specific Surprising Payoff}",
            "Why {Member/BTS} Just {Specific Milestone}",
        ],
        "avoid_patterns": [
            "Generic 'Did you know' openings",
            "Channel greetings or slow intros",
            "Vague clickbait without source payoff",
        ],
    },
    "priority_topics": [],
    "top_performing_videos": [],
    "underperforming_patterns": [],
    "action_history": [],
}


def load_strategy(path: Path = DEFAULT_STRATEGY_PATH) -> dict[str, Any]:
    """Load channel strategy JSON safely, merging missing defaults."""
    strategy = copy.deepcopy(DEFAULT_STRATEGY)
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for key, val in loaded.items():
                    if isinstance(val, dict) and isinstance(strategy.get(key), dict):
                        strategy[key].update(val)
                    else:
                        strategy[key] = val
        except (OSError, ValueError) as exc:
            logger.warning("Failed to parse %s (%s); using defaults.", path, exc)
    return strategy


def save_strategy(strategy: dict[str, Any], path: Path = DEFAULT_STRATEGY_PATH) -> Path:
    """Persist channel strategy JSON atomically."""
    strategy["updated_at"] = datetime.now(timezone.utc).isoformat()
    # Keep bounded history lists so git repo stays compact
    strategy["priority_topics"] = list(strategy.get("priority_topics", []))[:15]
    strategy["top_performing_videos"] = list(strategy.get("top_performing_videos", []))[:20]
    strategy["underperforming_patterns"] = list(strategy.get("underperforming_patterns", []))[:20]
    strategy["action_history"] = list(strategy.get("action_history", []))[-100:]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(strategy, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def has_recent_action(
    strategy: dict[str, Any],
    video_id: str,
    action_name: str,
    cooldown_hours: float = 24.0,
) -> bool:
    """Return True if `action_name` was already executed on `video_id` within cooldown."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=cooldown_hours)
    for entry in reversed(strategy.get("action_history", [])):
        if entry.get("video_id") != video_id or entry.get("action") != action_name:
            continue
        if not entry.get("success", False):
            continue
        ts_raw = entry.get("timestamp")
        if not ts_raw:
            return True
        try:
            ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts >= cutoff:
                return True
        except ValueError:
            return True
    return False


def record_action(
    strategy: dict[str, Any],
    video_id: str,
    action: str,
    reason: str,
    success: bool,
    details: Optional[dict[str, Any]] = None,
) -> None:
    """Append an action audit entry to strategy memory."""
    strategy.setdefault("action_history", []).append({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "video_id": video_id,
        "action": action,
        "reason": reason[:300],
        "success": bool(success),
        "details": details or {},
    })


def pop_priority_topic(strategy: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Return the highest-priority pending viral topic if available."""
    topics = strategy.get("priority_topics", [])
    for item in topics:
        if isinstance(item, dict) and not item.get("consumed"):
            return item
    return None


def mark_priority_topic_consumed(
    topic_text: str,
    path: Path = DEFAULT_STRATEGY_PATH,
) -> None:
    """Mark a queued priority topic as consumed so it is not repeated endlessly."""
    if not topic_text:
        return
    strategy = load_strategy(path)
    changed = False
    for item in strategy.get("priority_topics", []):
        if isinstance(item, dict) and item.get("topic") == topic_text and not item.get("consumed"):
            item["consumed"] = True
            item["consumed_at"] = datetime.now(timezone.utc).isoformat()
            changed = True
    if changed:
        save_strategy(strategy, path)


def format_strategy_guidance(strategy: dict[str, Any]) -> str:
    """Summarize learned viral guidance as compact prompt context for generators/agents."""
    cp = strategy.get("content_preferences", {})
    hooks = cp.get("preferred_hook_styles", [])[:4]
    title_patterns = cp.get("winning_title_patterns", [])[:4]
    avoid = cp.get("avoid_patterns", [])[:5]
    top_videos = strategy.get("top_performing_videos", [])[:3]
    priority = [t.get("topic") for t in strategy.get("priority_topics", []) if isinstance(t, dict) and not t.get("consumed")][:3]

    lines = []
    if hooks:
        lines.append("Winning hook patterns: " + " | ".join(hooks))
    if title_patterns:
        lines.append("Winning title patterns: " + " | ".join(title_patterns))
    if avoid:
        lines.append("Avoid these low-retention patterns: " + " | ".join(avoid))
    if top_videos:
        titles = [f"'{v.get('title', '')}' ({v.get('views', 0)} views)" for v in top_videos if v.get("title")]
        if titles:
            lines.append("Recent top-performing channel videos: " + ", ".join(titles))
    if priority:
        lines.append("Priority high-demand topics from audience signals: " + " | ".join(priority))
    return "\n".join(lines)

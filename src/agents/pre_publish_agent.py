"""
pre_publish_agent.py — Agent 1: Pre-Publish Quality & Virality Gatekeeper.

Ensures every YouTube Short or Long-Form video is production-ready and
optimized for viral reach BEFORE upload:
  1. Script & Hook Audit + Auto-Upgrade (via free Groq/Gemini LLM + channel learnings)
  2. Title, Description & Tags CTR/SEO Optimization
  3. Voice & Audio Diagnostics (ffprobe, volumedetect, silencedetect, WPM, VTT sync)
  4. Entire Video & Thumbnail Integrity (ffprobe streams, A/V sync, blackdetect, frame check)
  5. Autonomous Auto-Repair (rewrites weak scripts/titles, normalizes audio, triggers rebuilds)

Zero paid services required.
"""

import argparse
import json
import logging
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from PIL import Image, ImageStat

from src.agents.llm_client import call_free_llm_json, has_any_llm_key
from src.agents.strategy_store import format_strategy_guidance, load_strategy

logger = logging.getLogger("agents.pre_publish")

BTS_RELEVANCE_TERMS = [
    "bts", "bangtan", "army", "namjoon", "rm", "seokjin", "jin",
    "yoongi", "suga", "agust d", "hoseok", "j-hope", "jhope",
    "jimin", "taehyung", "v", "jungkook", "jk", "bighit", "hybe",
]

GENERIC_OPENERS = (
    "did you know",
    "hello everyone",
    "hey guys",
    "welcome back",
    "in this video",
    "today we are",
    "have you ever wondered",
)


def _contains_bts_term(text: str) -> bool:
    lower = (text or "").lower()
    return any(re.search(rf"\b{re.escape(term)}\b", lower) for term in BTS_RELEVANCE_TERMS)


def _run_ffprobe(path: Path) -> dict[str, Any]:
    if not shutil.which("ffprobe") or not path.exists() or path.stat().st_size == 0:
        return {}
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", str(path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception as exc:
        logger.warning("ffprobe failed on %s: %s", path, exc)
    return {}


def _detect_audio_volume(audio_path: Path) -> dict[str, Optional[float]]:
    if not shutil.which("ffmpeg") or not audio_path.exists() or audio_path.stat().st_size == 0:
        return {"mean_volume": None, "max_volume": None}
    try:
        res = subprocess.run(
            ["ffmpeg", "-i", str(audio_path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        mean_m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", res.stderr)
        max_m = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", res.stderr)
        return {
            "mean_volume": float(mean_m.group(1)) if mean_m else None,
            "max_volume": float(max_m.group(1)) if max_m else None,
        }
    except Exception as exc:
        logger.warning("volumedetect failed on %s: %s", audio_path, exc)
        return {"mean_volume": None, "max_volume": None}


def _detect_silence_seconds(audio_path: Path) -> float:
    if not shutil.which("ffmpeg") or not audio_path.exists() or audio_path.stat().st_size == 0:
        return 0.0
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-i", str(audio_path),
                "-af", "silencedetect=noise=-40dB:d=0.6",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        durations = [float(m) for m in re.findall(r"silence_duration:\s*(\d+(?:\.\d+)?)", res.stderr)]
        return round(sum(durations), 3)
    except Exception:
        return 0.0


def _detect_black_segments(video_path: Path) -> float:
    if not shutil.which("ffmpeg") or not video_path.exists() or video_path.stat().st_size == 0:
        return 0.0
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-i", str(video_path),
                "-vf", "blackdetect=d=0.5:pix_th=0.10",
                "-an", "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        durations = [float(m) for m in re.findall(r"black_duration:(\d+(?:\.\d+)?)", res.stderr)]
        return round(sum(durations), 3)
    except Exception:
        return 0.0


def _sample_frame_variance(video_path: Path, timestamp_s: float) -> Optional[float]:
    if not shutil.which("ffmpeg") or not video_path.exists() or video_path.stat().st_size == 0:
        return None
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
        frame_path = Path(tmp.name)
    try:
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-ss", f"{max(0.0, timestamp_s):.2f}",
                "-i", str(video_path), "-frames:v", "1", "-q:v", "4", str(frame_path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res.returncode != 0 or not frame_path.exists() or frame_path.stat().st_size == 0:
            return None
        with Image.open(frame_path) as img:
            stat = ImageStat.Stat(img.convert("RGB"))
            return round(sum(stat.stddev) / 3.0, 2)
    except Exception:
        return None
    finally:
        frame_path.unlink(missing_ok=True)


def _parse_vtt_cues(vtt_path: Path) -> list[tuple[float, float, str]]:
    if not vtt_path.exists():
        return []
    text = vtt_path.read_text(encoding="utf-8", errors="ignore")
    if "WEBVTT" not in text:
        return []
    pattern = re.compile(
        r"(\d{2}:\d{2}:\d{2}\.\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}\.\d{3})\s*\n(.+?)(?=\n\n|\Z)",
        re.DOTALL,
    )
    def to_sec(ts: str) -> float:
        h, m, s = ts.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s)

    cues = []
    for match in pattern.finditer(text):
        cues.append((to_sec(match.group(1)), to_sec(match.group(2)), match.group(3).strip()))
    return cues


class PrePublishAgent:
    """
    Autonomous Pre-Publish Quality & Virality Gatekeeper Agent.

    Audits script, title/metadata, voice/audio, video render, and thumbnail;
    autonomously repairs issues when possible; blocks broken uploads.
    """

    def __init__(self, mode: str = "shorts", dry_run: bool = False):
        if mode not in {"shorts", "longform"}:
            raise ValueError(f"Unsupported PrePublishAgent mode: {mode}")
        self.mode = mode
        self.dry_run = dry_run
        self.strategy = load_strategy()

    # ── 1. Script & Hook Audit ────────────────────────────────────────────────
    def audit_script(self, script_data: dict[str, Any]) -> dict[str, Any]:
        issues: list[str] = []
        warnings: list[str] = []
        score = 100

        narration = (script_data.get("narration") or "").strip()
        hook_text = (script_data.get("hook_text") or "").strip()
        viewer_question = (script_data.get("viewer_question") or "").strip()
        words = narration.split()
        word_count = len(words)

        if not narration:
            return {"score": 0, "critical": ["Narration text is empty."], "warnings": [], "word_count": 0}

        if not _contains_bts_term(narration + " " + hook_text + " " + script_data.get("title", "")):
            issues.append("Script fails BTS relevance check.")
            score -= 50

        first_sentence = re.split(r"[.!?]+", narration)[0].strip().lower()
        if any(first_sentence.startswith(op) for op in GENERIC_OPENERS):
            warnings.append("Opening line uses a generic opener instead of a direct pattern interrupt.")
            score -= 18

        if self.mode == "shorts":
            if word_count < 40 or word_count > 70:
                issues.append(f"Shorts narration word count ({word_count}) is outside 40-70 range.")
                score -= 25
            elif not (45 <= word_count <= 65):
                warnings.append(f"Shorts word count ({word_count}) is slightly outside optimal 45-65 range.")
                score -= 8

            if not hook_text or len(hook_text.split()) > 8:
                warnings.append("Hook banner text should be punchy (2-6 words) for first-frame retention.")
                score -= 10
        else:
            chapters = script_data.get("chapters", [])
            if len(chapters) < 4:
                issues.append(f"Long-form script has only {len(chapters)} chapters (expected 5).")
                score -= 30
            if word_count < 600:
                warnings.append(f"Long-form narration is short ({word_count} words) for 8-10 min retention.")
                score -= 15

        if not viewer_question or "?" not in viewer_question:
            warnings.append("Missing story-specific viewer question to spark comments.")
            score -= 10

        return {
            "score": max(0, score),
            "critical": issues,
            "warnings": warnings,
            "word_count": word_count,
        }

    def _optimize_script_with_llm(self, script_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Upgrade weak Shorts hook/narration using free LLM while keeping facts grounded."""
        if self.dry_run or not has_any_llm_key() or self.mode != "shorts":
            return script_data, False

        guidance = format_strategy_guidance(self.strategy)
        system_prompt = (
            "You are an expert BTS YouTube Shorts viral script editor. "
            "Improve the hook and pacing of the provided script WITHOUT inventing ANY facts, numbers, quotes, or claims. "
            "Keep every factual detail strictly anchored to the original script and source title. "
            "Rules: narration MUST be 48-60 words, open immediately on the most surprising concrete detail (no 'Did you know' or greeting), "
            "keep a tight hook -> context -> payoff arc, include a brief natural subscribe invitation before the final viewer question, "
            "and keep hook_text to 3-5 punchy words. Return JSON with keys: hook_text, narration, title, viewer_question."
        )
        user_prompt = (
            f"Original script JSON:\n{json.dumps({k: script_data.get(k) for k in ('hook_text', 'title', 'viewer_question', 'narration', 'source_title', 'source_publisher')}, ensure_ascii=False)}\n\n"
            f"Channel performance learnings:\n{guidance}"
        )
        try:
            upgraded = call_free_llm_json(system_prompt, user_prompt, temperature=0.45, max_tokens=900)
            new_narration = (upgraded.get("narration") or "").strip()
            new_words = new_narration.split()
            if (
                45 <= len(new_words) <= 65
                and _contains_bts_term(new_narration)
                and not any(new_narration.lower().startswith(op) for op in GENERIC_OPENERS)
            ):
                updated = dict(script_data)
                updated["narration"] = new_narration
                updated["word_count"] = len(new_words)
                if upgraded.get("hook_text"):
                    updated["hook_text"] = upgraded["hook_text"].strip()[:55]
                if upgraded.get("title") and len(upgraded["title"].strip()) <= 60:
                    updated["title"] = upgraded["title"].strip()
                if upgraded.get("viewer_question"):
                    updated["viewer_question"] = upgraded["viewer_question"].strip()
                logger.info("PrePublishAgent upgraded script hook/pacing (%d words).", len(new_words))
                return updated, True
        except Exception as exc:
            logger.warning("PrePublishAgent script LLM upgrade skipped: %s", exc)
        return script_data, False

    # ── 2. Title & Metadata Audit ─────────────────────────────────────────────
    def audit_metadata(self, metadata: dict[str, Any], script_data: dict[str, Any]) -> dict[str, Any]:
        issues: list[str] = []
        warnings: list[str] = []
        score = 100

        title = (metadata.get("title") or "").strip()
        description = (metadata.get("description") or "").strip()
        tags = metadata.get("tags") or []
        max_len = 60 if self.mode == "shorts" else 90

        if not title:
            issues.append("Video title is missing.")
            score -= 50
        else:
            if len(title) > max_len:
                warnings.append(f"Title length ({len(title)}) exceeds {max_len} chars and may truncate on mobile.")
                score -= 15
            if len(title) < 15:
                warnings.append("Title is too short to convey curiosity or search context.")
                score -= 15
            if not _contains_bts_term(title):
                warnings.append("Title does not include BTS or a member name for discovery.")
                score -= 15
            if title.isupper():
                warnings.append("All-caps title reduces trust and CTR.")
                score -= 10

        if len(description) < 40:
            warnings.append("Description is too sparse for YouTube search indexing.")
            score -= 10
        if not tags:
            warnings.append("Tags list is empty.")
            score -= 10

        return {"score": max(0, score), "critical": issues, "warnings": warnings}

    def _optimize_metadata(self, metadata: dict[str, Any], script_data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Deterministically fix metadata issues and optionally boost CTR title via free LLM."""
        updated = dict(metadata)
        changed = False
        max_len = 60 if self.mode == "shorts" else 90

        title = re.sub(r"\s+", " ", (updated.get("title") or script_data.get("title") or "")).strip()
        if not self.dry_run and has_any_llm_key():
            guidance = format_strategy_guidance(self.strategy)
            system_prompt = (
                "You are a YouTube CTR strategist for a BTS channel. "
                "Generate 3 accurate, high-curiosity title candidates strictly grounded in the script. "
                f"Each title MUST be <= {max_len} characters, contain 'BTS' or the featured member's name, "
                "avoid clickbait lies, avoid all-caps, and maximize human curiosity. "
                "Return JSON: {\"candidates\": [{\"title\": \"...\", \"reason\": \"...\"}], \"best_index\": 0}."
            )
            user_prompt = (
                f"Current title: {title}\n"
                f"Hook: {script_data.get('hook_text', '')}\n"
                f"Narration: {script_data.get('narration', '')[:500]}\n"
                f"Channel learnings:\n{guidance}"
            )
            try:
                res = call_free_llm_json(system_prompt, user_prompt, temperature=0.5, max_tokens=500)
                cands = res.get("candidates") or []
                idx = int(res.get("best_index", 0))
                if isinstance(cands, list) and cands:
                    chosen = cands[idx] if 0 <= idx < len(cands) else cands[0]
                    cand_title = re.sub(r"\s+", " ", (chosen.get("title") or "")).strip()
                    if 15 <= len(cand_title) <= max_len and _contains_bts_term(cand_title) and not cand_title.isupper():
                        if cand_title != title:
                            title = cand_title
                            changed = True
                            logger.info("PrePublishAgent optimized title -> '%s'", title)
            except Exception as exc:
                logger.warning("PrePublishAgent title LLM optimization skipped: %s", exc)

        if not _contains_bts_term(title):
            suffix = " | BTS"
            title = (title[: max_len - len(suffix)].rstrip(" -|") + suffix).strip()
            changed = True
        if len(title) > max_len:
            title = title[:max_len].rsplit(" ", 1)[0].rstrip(" -|:,") or title[:max_len]
            changed = True
        if title != updated.get("title"):
            updated["title"] = title
            changed = True

        tags = [t.strip() for t in (updated.get("tags") or []) if isinstance(t, str) and t.strip()]
        for required_tag in ("BTS", "BTS ARMY", "Kpop"):
            if required_tag.lower() not in {t.lower() for t in tags}:
                tags.append(required_tag)
                changed = True
        updated["tags"] = tags[:15]

        return updated, changed

    # ── 3. Voice & Audio Audit ────────────────────────────────────────────────
    def audit_audio(self, audio_path: Path, vtt_path: Path, script_data: dict[str, Any]) -> dict[str, Any]:
        issues: list[str] = []
        warnings: list[str] = []
        score = 100

        if not audio_path.exists() or audio_path.stat().st_size == 0:
            if self.dry_run:
                return {"score": 80, "critical": [], "warnings": ["Dry-run placeholder audio."], "needs_norm": False, "needs_regen": False}
            return {"score": 0, "critical": [f"Audio file missing or empty: {audio_path}"], "warnings": [], "needs_norm": False, "needs_regen": True}

        probe = _run_ffprobe(audio_path)
        streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "audio"]
        if probe and not streams:
            issues.append("Audio file contains no valid audio stream.")
            return {"score": 0, "critical": issues, "warnings": warnings, "needs_norm": False, "needs_regen": True}

        duration = 0.0
        if streams:
            duration = float(streams[0].get("duration") or probe.get("format", {}).get("duration") or 0.0)
        elif not self.dry_run:
            warnings.append("ffprobe unavailable; skipping stream metadata verification.")

        if duration > 0:
            if self.mode == "shorts":
                if duration > 58.5:
                    issues.append(f"Shorts audio duration ({duration:.1f}s) exceeds 58.5s Shorts limit.")
                    score -= 35
                elif duration < 10.0 and not self.dry_run:
                    issues.append(f"Shorts audio duration ({duration:.1f}s) is too short (<10s).")
                    score -= 30
            else:
                if duration < 60.0 and not self.dry_run:
                    warnings.append(f"Long-form audio duration ({duration:.1f}s) is under 60s.")
                    score -= 15

        vol = _detect_audio_volume(audio_path)
        mean_db = vol.get("mean_volume")
        max_db = vol.get("max_volume")
        needs_norm = False
        needs_regen = False

        if mean_db is not None and not self.dry_run:
            if mean_db < -45.0 or (max_db is not None and max_db < -38.0):
                issues.append(f"Narration audio is near-silent (mean={mean_db} dB, max={max_db} dB).")
                score -= 50
                needs_regen = True
            elif mean_db < -22.0:
                warnings.append(f"Narration audio is quiet (mean={mean_db} dB); loudness normalization recommended.")
                score -= 12
                needs_norm = True

        silence_s = _detect_silence_seconds(audio_path)
        if duration > 0 and silence_s / duration > 0.35 and not self.dry_run:
            warnings.append(f"High silence ratio in narration ({silence_s:.1f}s / {duration:.1f}s).")
            score -= 15

        word_count = len((script_data.get("narration") or "").split())
        wpm = round((word_count / max(0.1, duration)) * 60.0, 1) if duration > 0 else 0.0
        if wpm > 0 and not self.dry_run:
            if wpm < 110 or wpm > 220:
                warnings.append(f"Speaking rate ({wpm} WPM) is outside ideal viral pacing (125-195 WPM).")
                score -= 10

        cues = _parse_vtt_cues(vtt_path)
        if not cues:
            warnings.append("WebVTT caption file missing or has no valid cues.")
            score -= 15
        else:
            prev_start = -1.0
            for start, end, _ in cues:
                if start < prev_start or end <= start:
                    warnings.append("WebVTT cues have non-monotonic or invalid timestamps.")
                    score -= 10
                    break
                prev_start = start

        return {
            "score": max(0, score),
            "critical": issues,
            "warnings": warnings,
            "duration_seconds": round(duration, 3),
            "mean_volume_db": mean_db,
            "max_volume_db": max_db,
            "silence_seconds": silence_s,
            "wpm": wpm,
            "vtt_cues": len(cues),
            "needs_norm": needs_norm,
            "needs_regen": needs_regen,
        }

    # ── 4. Video & Thumbnail Audit ────────────────────────────────────────────
    def audit_video(self, video_path: Path, expected_audio_duration: float) -> dict[str, Any]:
        issues: list[str] = []
        warnings: list[str] = []
        score = 100

        if not video_path.exists():
            return {"score": 0, "critical": [f"Video file missing: {video_path}"], "warnings": []}

        size_bytes = video_path.stat().st_size
        if self.dry_run and size_bytes <= 4096:
            return {"score": 85, "critical": [], "warnings": ["Dry-run placeholder video file."], "size_bytes": size_bytes}

        if size_bytes < 50_000:
            issues.append(f"Rendered video file is suspiciously small ({size_bytes} bytes).")
            return {"score": 0, "critical": issues, "warnings": warnings, "size_bytes": size_bytes}

        probe = _run_ffprobe(video_path)
        if not probe:
            warnings.append("ffprobe unavailable; could not inspect video streams.")
            return {"score": 75, "critical": [], "warnings": warnings, "size_bytes": size_bytes}

        v_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "video"]
        a_streams = [s for s in probe.get("streams", []) if s.get("codec_type") == "audio"]

        if not v_streams:
            issues.append("Rendered MP4 has no video stream.")
            score -= 60
        if not a_streams:
            issues.append("Rendered MP4 has no audio stream.")
            score -= 50

        v_dur = 0.0
        width = height = 0
        if v_streams:
            vs = v_streams[0]
            width = int(vs.get("width", 0))
            height = int(vs.get("height", 0))
            v_dur = float(vs.get("duration") or probe.get("format", {}).get("duration") or 0.0)
            exp_w, exp_h = (1080, 1920) if self.mode == "shorts" else (1920, 1080)
            if (width, height) != (exp_w, exp_h):
                issues.append(f"Video resolution {width}x{height} does not match expected {exp_w}x{exp_h}.")
                score -= 30
            if self.mode == "shorts" and v_dur > 59.5:
                issues.append(f"Shorts video duration ({v_dur:.1f}s) exceeds 59.5s limit.")
                score -= 30
            if expected_audio_duration > 0 and abs(v_dur - expected_audio_duration) > 2.5:
                warnings.append(f"A/V duration mismatch (video={v_dur:.2f}s, audio={expected_audio_duration:.2f}s).")
                score -= 15

        black_s = _detect_black_segments(video_path)
        if v_dur > 0 and black_s > max(1.5, v_dur * 0.25):
            issues.append(f"Video contains excessive black frames ({black_s:.1f}s).")
            score -= 35

        if v_dur > 0.5:
            variance = _sample_frame_variance(video_path, min(1.0, v_dur * 0.3))
            if variance is not None and variance < 4.0:
                issues.append(f"Sampled video frame appears blank/uniform (stddev={variance}).")
                score -= 35

        return {
            "score": max(0, score),
            "critical": issues,
            "warnings": warnings,
            "size_bytes": size_bytes,
            "width": width,
            "height": height,
            "duration_seconds": round(v_dur, 3),
            "black_seconds": black_s,
        }

    def audit_thumbnail(self, thumbnail_path: Optional[Path]) -> dict[str, Any]:
        if self.dry_run and (thumbnail_path is None or not thumbnail_path.exists()):
            return {"score": 85, "critical": [], "warnings": ["Dry-run skipped thumbnail rendering."]}

        if thumbnail_path is None or not thumbnail_path.exists():
            return {"score": 40, "critical": [], "warnings": ["Thumbnail image missing."]}

        try:
            with Image.open(thumbnail_path) as img:
                rgb = img.convert("RGB")
                w, h = rgb.size
                stddev = sum(ImageStat.Stat(rgb).stddev) / 3.0
        except Exception as exc:
            return {"score": 0, "critical": [f"Corrupt thumbnail image: {exc}"], "warnings": []}

        warnings: list[str] = []
        score = 100
        if stddev < 6.0:
            warnings.append("Thumbnail visual contrast is very low.")
            score -= 20
        if w < 720 or h < 720:
            warnings.append(f"Thumbnail resolution {w}x{h} is below HD.")
            score -= 15
        return {"score": score, "critical": [], "warnings": warnings, "width": w, "height": h}

    # ── Full Gatekeeper Run with Autonomous Auto-Repair ───────────────────────
    def run_gate(
        self,
        script_path: Path,
        metadata_path: Path,
        audio_path: Path,
        vtt_path: Path,
        video_path: Path,
        thumbnail_path: Optional[Path] = None,
        regenerate_audio_fn: Optional[Callable[[], dict[str, Any]]] = None,
        rebuild_video_fn: Optional[Callable[[], Path]] = None,
        rebuild_thumbnail_fn: Optional[Callable[[], Path]] = None,
        audit_output_path: Optional[Path] = None,
    ) -> dict[str, Any]:
        """
        Execute the full Pre-Publish Quality & Virality Gate.
        Autonomously upgrades scripts/titles, repairs audio/thumbnails, and rebuilds
        downstream renders when needed before signing off on YouTube upload.
        """
        actions_taken: list[str] = []
        script_data = json.loads(script_path.read_text(encoding="utf-8"))
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

        # Phase 1: Script check + autonomous upgrade
        script_audit = self.audit_script(script_data)
        needs_audio_rebuild = False
        needs_video_rebuild = False

        if script_audit["score"] < 82 or script_audit["warnings"] or script_audit["critical"]:
            upgraded_script, script_changed = self._optimize_script_with_llm(script_data)
            if script_changed:
                script_data = upgraded_script
                script_path.write_text(json.dumps(script_data, indent=2, ensure_ascii=False), encoding="utf-8")
                actions_taken.append("upgraded_script_hook_and_pacing")
                needs_audio_rebuild = True
                needs_video_rebuild = True
                script_audit = self.audit_script(script_data)

        # Phase 2: Title & Metadata CTR optimization
        optimized_meta, meta_changed = self._optimize_metadata(metadata, script_data)
        if meta_changed:
            metadata = optimized_meta
            metadata_path.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
            actions_taken.append("optimized_title_and_metadata")
        meta_audit = self.audit_metadata(metadata, script_data)

        # Phase 3: Voice & Audio check + repair
        if needs_audio_rebuild and regenerate_audio_fn is not None and not self.dry_run:
            regenerate_audio_fn()
            actions_taken.append("regenerated_tts_after_script_upgrade")

        audio_audit = self.audit_audio(audio_path, vtt_path, script_data)
        if audio_audit.get("needs_regen") and regenerate_audio_fn is not None and not self.dry_run:
            regenerate_audio_fn()
            actions_taken.append("regenerated_failed_audio")
            needs_video_rebuild = True
            audio_audit = self.audit_audio(audio_path, vtt_path, script_data)
        elif audio_audit.get("needs_norm") and shutil.which("ffmpeg") and not self.dry_run:
            from src.generate_audio import _normalize_audio_if_possible
            if _normalize_audio_if_possible(audio_path):
                actions_taken.append("normalized_audio_loudness")
                needs_video_rebuild = True
                audio_audit = self.audit_audio(audio_path, vtt_path, script_data)

        # Phase 4: Rebuild video/thumbnail if upstream fixes occurred, then audit
        if needs_video_rebuild and rebuild_video_fn is not None and not self.dry_run:
            video_path = rebuild_video_fn()
            actions_taken.append("rebuilt_video_after_repairs")

        if (thumbnail_path is None or not thumbnail_path.exists()) and rebuild_thumbnail_fn is not None and not self.dry_run:
            thumbnail_path = rebuild_thumbnail_fn()
            actions_taken.append("rebuilt_missing_thumbnail")

        video_audit = self.audit_video(video_path, float(audio_audit.get("duration_seconds", 0.0) or 0.0))
        thumb_audit = self.audit_thumbnail(thumbnail_path)

        critical_failures = (
            script_audit["critical"]
            + meta_audit["critical"]
            + audio_audit["critical"]
            + video_audit["critical"]
            + thumb_audit["critical"]
        )

        overall_score = round(
            0.25 * script_audit["score"]
            + 0.25 * meta_audit["score"]
            + 0.20 * audio_audit["score"]
            + 0.20 * video_audit["score"]
            + 0.10 * thumb_audit["score"],
            1,
        )

        if critical_failures:
            status = "BLOCKED"
        elif actions_taken:
            status = "FIXED_AND_APPROVED"
        else:
            status = "APPROVED"

        report = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "mode": self.mode,
            "dry_run": self.dry_run,
            "status": status,
            "overall_score": overall_score,
            "actions_taken": actions_taken,
            "critical_failures": critical_failures,
            "pillars": {
                "script": script_audit,
                "title_metadata": meta_audit,
                "voice_audio": audio_audit,
                "video_render": video_audit,
                "thumbnail": thumb_audit,
            },
        }

        if audit_output_path is None:
            audit_output_path = video_path.parent / "pre_publish_audit.json"
        audit_output_path.parent.mkdir(parents=True, exist_ok=True)
        audit_output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

        logger.info(
            "PrePublishAgent verdict: %s (score=%.1f, actions=%s)",
            status,
            overall_score,
            actions_taken or ["none"],
        )
        return report


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Pre-Publish Quality & Virality Gatekeeper Agent")
    parser.add_argument("--mode", default="shorts", choices=["shorts", "longform"])
    parser.add_argument("--output-dir", default="output")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    out = Path(args.output_dir)
    video_name = "final_video.mp4" if args.mode == "shorts" else "longform_video.mp4"
    thumb_name = "shorts_thumbnail.jpg" if args.mode == "shorts" else "thumbnail.jpg"

    agent = PrePublishAgent(mode=args.mode, dry_run=args.dry_run)
    report = agent.run_gate(
        script_path=out / "script.json",
        metadata_path=out / "metadata.json",
        audio_path=out / "narration.mp3",
        vtt_path=out / "narration.vtt",
        video_path=out / video_name,
        thumbnail_path=out / thumb_name,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if report["status"] == "BLOCKED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()

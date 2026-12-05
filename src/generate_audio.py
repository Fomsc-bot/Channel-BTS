"""
generate_audio.py — Step 3 of YouTube Shorts & Long-Form Pipeline

Converts narration script to natural, high-clarity speech using free Neural TTS
(`edge-tts` — zero API key, studio-quality voices) with automatic `gTTS` fallback.
Builds exact word-level WebVTT timestamps for dynamic karaoke/phrase subtitles
and applies FFmpeg loudness normalization (-14 LUFS) for crisp mobile playback.

Usage:
    python src/generate_audio.py --script output/script.json
    python src/generate_audio.py --dry-run
"""

import argparse
import asyncio
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from src.agents.strategy_store import load_strategy

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("generate_audio")

DEFAULT_VOICE = "en-US-AvaNeural"
DEFAULT_RATE = "+8%"
FALLBACK_NEURAL_VOICES = ["en-US-AndrewNeural", "en-US-JennyNeural", "en-GB-SoniaNeural"]


def _format_vtt_time(seconds: float) -> str:
    """Format seconds into VTT time string (HH:MM:SS.mmm)."""
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int(round((seconds - int(seconds)) * 1000))
    if millis >= 1000:
        secs += 1
        millis -= 1000
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _write_vtt_from_boundaries(boundaries: list[dict], vtt_path: Path) -> None:
    """Write WebVTT word cues directly from Edge TTS WordBoundary timestamps."""
    lines = ["WEBVTT", ""]
    for cue in boundaries:
        word = (cue.get("text") or "").strip()
        if not word:
            continue
        start_s = max(0.0, float(cue["start_s"]))
        end_s = max(start_s + 0.08, float(cue["end_s"]))
        lines.append(f"{_format_vtt_time(start_s)} --> {_format_vtt_time(end_s)}")
        lines.append(word)
        lines.append("")
    vtt_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("Generated exact neural WebVTT timestamps (%d words) -> %s", len(boundaries), vtt_path)


def _generate_vtt_timestamps(text: str, duration: float, vtt_path: Path) -> None:
    """Generate estimated WebVTT timestamps when boundary events are unavailable."""
    words = text.split()
    if not words:
        vtt_path.write_text("WEBVTT\n\n", encoding="utf-8")
        return

    char_counts = [max(1, len(w)) for w in words]
    total_chars = sum(char_counts)

    vtt_content = ["WEBVTT", ""]
    current_time = 0.05
    usable_duration = max(1.0, duration - 0.15)

    for word, char_len in zip(words, char_counts):
        w_duration = max(0.16, (char_len / total_chars) * usable_duration)
        start_t = _format_vtt_time(current_time)
        current_time += w_duration
        end_t = _format_vtt_time(current_time)
        vtt_content.append(f"{start_t} --> {end_t}")
        vtt_content.append(word)
        vtt_content.append("")

    vtt_path.write_text("\n".join(vtt_content), encoding="utf-8")
    logger.info("Generated estimated WebVTT timestamps (%d words) -> %s", len(words), vtt_path)


async def _synthesize_edge_tts(
    text: str,
    mp3_path: Path,
    voice: str,
    rate: str,
) -> list[dict]:
    """Synthesize MP3 and collect WordBoundary timestamps via free edge-tts."""
    import edge_tts

    communicate = edge_tts.Communicate(
        text=text,
        voice=voice,
        rate=rate,
        boundary="WordBoundary",
    )
    boundaries: list[dict] = []
    audio_chunks = bytearray()

    async for chunk in communicate.stream():
        ctype = chunk.get("type")
        if ctype == "audio":
            audio_chunks.extend(chunk.get("data", b""))
        elif ctype == "WordBoundary":
            offset_s = float(chunk.get("offset", 0)) / 10_000_000.0
            dur_s = float(chunk.get("duration", 0)) / 10_000_000.0
            boundaries.append({
                "text": chunk.get("text", ""),
                "start_s": offset_s,
                "end_s": offset_s + max(0.08, dur_s),
            })

    if not audio_chunks:
        raise RuntimeError(f"edge-tts returned 0 audio bytes for voice '{voice}'")

    mp3_path.parent.mkdir(parents=True, exist_ok=True)
    mp3_path.write_bytes(bytes(audio_chunks))
    return boundaries


def _generate_edge_tts(
    text: str,
    mp3_path: Path,
    voice: str,
    rate: str,
    fallback_voices: Optional[list[str]] = None,
) -> tuple[str, list[dict]]:
    """Run edge-tts with automatic neural voice fallback."""
    voices_to_try = list(dict.fromkeys([voice, *(fallback_voices or FALLBACK_NEURAL_VOICES)]))
    last_err: Optional[Exception] = None
    for candidate_voice in voices_to_try:
        try:
            logger.info("Generating free neural TTS via edge-tts (voice=%s, rate=%s)...", candidate_voice, rate)
            boundaries = asyncio.run(_synthesize_edge_tts(text, mp3_path, candidate_voice, rate))
            logger.info("Neural TTS audio saved -> %s", mp3_path)
            return candidate_voice, boundaries
        except Exception as exc:
            last_err = exc
            logger.warning("edge-tts failed for voice '%s': %s", candidate_voice, exc)
    raise RuntimeError(f"All edge-tts voices failed: {last_err}")


def _generate_gtts_fallback(text: str, mp3_path: Path, lang: str = "en") -> str:
    """Fallback to gTTS if edge-tts is unavailable."""
    from gtts import gTTS

    mp3_path.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Falling back to gTTS (lang=%s)...", lang)
    tts = gTTS(text=text, lang=lang if len(lang) <= 5 else "en", slow=False)
    tts.save(str(mp3_path))
    logger.info("gTTS audio saved -> %s", mp3_path)
    return f"gtts:{lang}"


def _normalize_audio_if_possible(mp3_path: Path) -> bool:
    """Normalize speech loudness (-14 LUFS) with FFmpeg for crisp mobile audio."""
    if not shutil.which("ffmpeg") or not mp3_path.exists() or mp3_path.stat().st_size == 0:
        return False

    tmp_path = mp3_path.with_suffix(".norm.mp3")
    cmd = [
        "ffmpeg", "-y",
        "-i", str(mp3_path),
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=9",
        "-c:a", "libmp3lame",
        "-b:a", "128k",
        "-ar", "44100",
        str(tmp_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 1000:
        tmp_path.replace(mp3_path)
        logger.info("Normalized narration audio loudness (-14 LUFS) -> %s", mp3_path)
        return True
    if tmp_path.exists():
        tmp_path.unlink(missing_ok=True)
    return False


def _get_audio_duration(mp3_path: Path) -> float:
    """Use ffprobe or fallback to estimate audio duration in seconds."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_streams", str(mp3_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        info = json.loads(result.stdout)
        for stream in info.get("streams", []):
            if stream.get("codec_type") == "audio":
                return float(stream.get("duration", 0))
    except Exception as e:
        logger.warning("ffprobe duration check warning: %s", e)

    try:
        bytes_count = mp3_path.stat().st_size
        return max(5.0, round(bytes_count / 16000.0, 2))
    except Exception:
        return 20.0


def generate_audio(
    script_path: Path,
    output_dir: Path,
    voice: Optional[str] = None,
    voice_rate: Optional[str] = None,
) -> dict:
    """
    Generate expressive speech narration and synchronized WebVTT timestamps.
    """
    with open(script_path, encoding="utf-8") as f:
        script_data = json.load(f)

    narration = script_data.get("narration", "").strip()
    if not narration:
        raise ValueError(f"No 'narration' text found in {script_path}")

    strategy = load_strategy()
    audio_prefs = strategy.get("audio_preferences", {})
    chosen_voice = (
        voice
        or os.environ.get("TTS_VOICE", "").strip()
        or audio_prefs.get("preferred_voice", DEFAULT_VOICE)
    )
    chosen_rate = (
        voice_rate
        or os.environ.get("TTS_RATE", "").strip()
        or audio_prefs.get("voice_rate", DEFAULT_RATE)
    )
    # Long-form commentary sounds better at natural pacing (+2% vs +8% for Shorts)
    if not voice_rate and script_data.get("niche") == "bts_longform":
        chosen_rate = "+2%"

    mp3_path = output_dir / "narration.mp3"
    vtt_path = output_dir / "narration.vtt"

    boundaries: list[dict] = []
    engine = "edge-tts"
    used_voice = chosen_voice

    try:
        used_voice, boundaries = _generate_edge_tts(
            narration,
            mp3_path,
            voice=chosen_voice,
            rate=chosen_rate,
            fallback_voices=audio_prefs.get("fallback_voices"),
        )
    except Exception as exc:
        logger.warning("Neural TTS unavailable (%s); using gTTS fallback.", exc)
        engine = "gtts"
        used_voice = _generate_gtts_fallback(narration, mp3_path, lang="en")

    normalized = _normalize_audio_if_possible(mp3_path)
    duration = _get_audio_duration(mp3_path)
    logger.info("Speech audio duration: %.2fs (engine=%s, voice=%s)", duration, engine, used_voice)

    if boundaries:
        _write_vtt_from_boundaries(boundaries, vtt_path)
    else:
        _generate_vtt_timestamps(narration, duration, vtt_path)

    word_count = len(narration.split())
    wpm = round((word_count / max(0.1, duration)) * 60.0, 1)

    result = {
        "mp3_path": str(mp3_path),
        "vtt_path": str(vtt_path),
        "duration_seconds": round(duration, 3),
        "voice": used_voice,
        "voice_rate": chosen_rate,
        "engine": engine,
        "normalized": normalized,
        "word_count": word_count,
        "wpm": wpm,
        "boundary_cues": len(boundaries),
        "narration": narration,
    }

    result_path = output_dir / "audio_meta.json"
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    logger.info("Audio metadata saved -> %s (WPM=%.1f)", result_path, wpm)
    return result


# ── DRY RUN ────────────────────────────────────────────────────────────────────
_DRY_RUN_VTT = """WEBVTT

00:00:00.100 --> 00:00:00.500
BTS

00:00:00.500 --> 00:00:00.900
holds

00:00:00.900 --> 00:00:01.300
over

00:00:01.300 --> 00:00:01.800
thirty

00:00:01.800 --> 00:00:02.300
Guinness

00:00:02.300 --> 00:00:02.800
World

00:00:02.800 --> 00:00:03.300
Records
"""


def _dry_run(output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = output_dir / "narration.mp3"
    vtt_path = output_dir / "narration.vtt"

    duration = 22.0
    if shutil.which("ffmpeg"):
        # Produce a valid silent/gentle-tone MP3 so pre-publish audio validation works even in dry-run
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", "sine=frequency=440:duration=22",
                "-af", "volume=0.2",
                "-c:a", "libmp3lame", "-b:a", "128k",
                str(mp3_path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode != 0:
            mp3_path.write_bytes(b"")
    else:
        mp3_path.write_bytes(b"")

    vtt_path.write_text(_DRY_RUN_VTT, encoding="utf-8")

    result = {
        "mp3_path": str(mp3_path),
        "vtt_path": str(vtt_path),
        "duration_seconds": duration,
        "voice": DEFAULT_VOICE,
        "voice_rate": DEFAULT_RATE,
        "engine": "dry_run",
        "normalized": False,
        "word_count": 52,
        "wpm": 141.8,
        "boundary_cues": 7,
        "narration": "Dry run narration audio.",
        "dry_run": True,
    }
    result_path = output_dir / "audio_meta.json"
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    logger.info("DRY RUN audio files written.")
    return result


def main():
    parser = argparse.ArgumentParser(description="Generate neural TTS audio & karaoke WebVTT timestamps.")
    parser.add_argument("--script", default="output/script.json", help="Path to script.json")
    parser.add_argument("--output", default="output", help="Output directory")
    parser.add_argument("--voice", default=None, help="Edge TTS voice (e.g. en-US-AvaNeural)")
    parser.add_argument("--rate", default=None, help="Speech rate (e.g. +8%%)")
    parser.add_argument("--dry-run", action="store_true", help="Skip TTS API; write placeholders")
    args = parser.parse_args()

    output_dir = Path(args.output)

    if args.dry_run:
        result = _dry_run(output_dir)
        print(json.dumps(result, indent=2))
        return

    result = generate_audio(Path(args.script), output_dir, voice=args.voice, voice_rate=args.rate)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

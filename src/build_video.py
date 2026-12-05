"""
build_video.py — Remotion & MoneyPrinterTurbo Video Compositor Engine

Assembles a viral 9:16 YouTube Short:
  1. Multi-clip visual scene concatenation (video clips + Ken Burns pan-zoom photos)
  2. Readable timed phrase captions with high-contrast styling
  3. Hook text banner overlay (first 2.5s)
  4. Animated YouTube "SUBSCRIBE" conversion badge popup during CTA
  5. Top/bottom video duration progress bar
  6. Clean speech-only audio track

Usage:
    python src/build_video.py --output output/final_video.mp4
    python src/build_video.py --dry-run
"""

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Optional, List
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("build_video")

VIDEO_WIDTH = 1080
VIDEO_HEIGHT = 1920
FPS = 30
DEFAULT_FONT = "assets/fonts/Montserrat-Bold.ttf"
FALLBACK_FONT = "DejaVuSans-Bold"
SYSTEM_FONT_CANDIDATES = [
    "assets/fonts/Montserrat-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arial.ttf",
]
SUBSCRIBE_BADGE_PATH = "assets/subscribe_badge.png"
LOGO_PATH = "assets/logo.png"


def _resolve_font_drawtext_arg(font_path: str) -> str:
    """Return a valid FFmpeg drawtext fontfile/font argument without crashing fontconfig."""
    candidates = [font_path, *SYSTEM_FONT_CANDIDATES]
    for candidate in candidates:
        p = Path(candidate)
        if p.is_file():
            escaped = str(p.resolve()).replace("\\", "/").replace(":", "\\:")
            return f"fontfile='{escaped}'"
    return f"font='{FALLBACK_FONT}'"


def _prepare_bts_base_frame(source_image: Path, dest_path: Path) -> Path:
    """Pre-compose uncropped source photo over a blurred dark-purple backdrop."""
    with Image.open(source_image) as orig:
        rgb = orig.convert("RGB")
    bg = ImageOps.fit(rgb, (VIDEO_WIDTH, VIDEO_HEIGHT), method=Image.Resampling.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=28))
    tint = Image.new("RGBA", (VIDEO_WIDTH, VIDEO_HEIGHT), (24, 10, 42, 130))
    bg = Image.alpha_composite(bg.convert("RGBA"), tint).convert("RGB")

    fg = ImageOps.contain(rgb, (VIDEO_WIDTH - 48, int(VIDEO_HEIGHT * 0.56)), method=Image.Resampling.LANCZOS)
    fg_x = (VIDEO_WIDTH - fg.width) // 2
    fg_y = 290 + (int(VIDEO_HEIGHT * 0.56) - fg.height) // 2
    bg.paste(fg, (fg_x, fg_y))

    draw = ImageDraw.Draw(bg)
    draw.rectangle(
        [fg_x - 3, fg_y - 3, fg_x + fg.width + 3, fg_y + fg.height + 3],
        outline=(216, 180, 254),
        width=4,
    )
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    bg.save(dest_path, "JPEG", quality=93)
    return dest_path


def create_short_thumbnail(image_path: Path, title: str, output_path: Path) -> Path:
    """Create a portrait Shorts thumbnail using this video's relevant source image."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(image_path) as source:
        thumbnail = ImageOps.fit(
            source.convert("RGB"), (1080, 1920), method=Image.Resampling.LANCZOS
        )

    # A subtle lower gradient keeps the source photo visible while making the
    # title readable on bright or busy images.
    shade = Image.new("RGBA", thumbnail.size, (0, 0, 0, 0))
    pixels = shade.load()
    for y in range(1280, 1920):
        alpha = int(185 * (y - 1280) / 640)
        for x in range(1080):
            pixels[x, y] = (0, 0, 0, alpha)
    thumbnail = Image.alpha_composite(thumbnail.convert("RGBA"), shade)

    draw = ImageDraw.Draw(thumbnail)
    font_path = Path(DEFAULT_FONT)
    font_size = 84
    try:
        font = ImageFont.truetype(str(font_path), font_size) if font_path.exists() else ImageFont.truetype("arial.ttf", font_size)
    except OSError:
        font = ImageFont.load_default()
    words = title.strip().upper().split()
    lines, line = [], ""
    for word in words:
        candidate = f"{line} {word}".strip()
        if line and draw.textbbox((0, 0), candidate, font=font, stroke_width=3)[2] > 940:
            lines.append(line)
            line = word
        else:
            line = candidate
    if line:
        lines.append(line)
    lines = lines[:4]
    y = 1450 - len(lines) * 95
    for text in lines:
        draw.text((70, y), text, font=font, fill="white", stroke_width=4, stroke_fill="black")
        y += 105

    thumbnail.convert("RGB").save(output_path, "JPEG", quality=90, optimize=True)
    logger.info("Created relevant Shorts thumbnail -> %s", output_path)
    return output_path


def parse_vtt(vtt_path: Path) -> List[dict]:
    """Parse WebVTT file into word-timestamp entries."""
    if not vtt_path.exists():
        return []

    entries = []
    with open(vtt_path, encoding="utf-8") as f:
        content = f.read()

    pattern = re.compile(
        r"(\d{2}:\d{2}:\d{2}\.\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}\.\d{3})\s*\n(.+?)(?=\n\n|\Z)",
        re.DOTALL,
    )
    for m in pattern.finditer(content):
        start_s = _vtt_time_to_s(m.group(1))
        end_s = _vtt_time_to_s(m.group(2))
        word = m.group(3).strip()
        if word:
            entries.append({"word": word, "start_s": start_s, "end_s": end_s})

    # Show short, readable phrase captions instead of flashing one word at a time.
    grouped = []
    for offset in range(0, len(entries), 3):
        chunk = entries[offset:offset + 3]
        grouped.append({
            "word": " ".join(entry["word"] for entry in chunk),
            "start_s": chunk[0]["start_s"],
            "end_s": chunk[-1]["end_s"],
        })

    logger.info(f"Parsed {len(grouped)} phrase caption groups from VTT.")
    return grouped


def _vtt_time_to_s(t: str) -> float:
    parts = t.split(":")
    h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
    return h * 3600 + m * 60 + s


def _build_filter_complex(
    words: List[dict],
    total_duration: float,
    hook_text_path: Path,
    font_path: str,
    scenes_meta: List[dict],
    subscribe_badge_exists: bool,
    logo_exists: bool,
    niche: str = "bts",
    background_music_exists: bool = False,
) -> tuple[str, str, str]:
    """
    Build complete FFmpeg filtergraph string including multi-scene visuals,
    karaoke captions, subscribe popup, progress bar, and narration audio.
    """
    filters = []
    
    # ── 1. Visual Composition (Scenes) ──
    filters.append(
        f"[0:v]scale={VIDEO_WIDTH}:{VIDEO_HEIGHT}:force_original_aspect_ratio=increase,"
        f"crop={VIDEO_WIDTH}:{VIDEO_HEIGHT},"
        f"setsar=1[v_base]"
    )

    font_arg = _resolve_font_drawtext_arg(font_path)

    # ── 2. Hook Text Overlay (0s - 2.5s) ──
    hook_duration = 2.5
    hook_path_escaped = str(hook_text_path.resolve()).replace("\\", "/").replace(":", "\\:")
    filters.append(
        f"[v_base]drawtext="
        f"{font_arg}:"
        f"textfile='{hook_path_escaped}':"
        f"fontsize=115:"
        f"fontcolor=white:"
        f"bordercolor=black:"
        f"borderw=10:"
        f"shadowx=8:shadowy=8:shadowcolor=black@0.8:"
        f"x=(w-text_w)/2:"
        f"y=h*0.14:"
        f"enable='between(t,0,{hook_duration})'[v_hook]"
    )

    # ── 3. Remotion Word-by-Word Karaoke Subtitles ──
    current_label = "v_hook"
    if niche == "bts":
        filters.append(
            f"[{current_label}]drawtext="
            f"{font_arg}:"
            "text='BTS SPOTLIGHT':fontsize=32:fontcolor=white:"
            "box=1:boxcolor=0x2A164D@0.88:boxborderw=14:"
            "x=48:y=60[v_brand]"
        )
        current_label = "v_brand"
    caption_y = int(VIDEO_HEIGHT * 0.65)

    for i, entry in enumerate(words):
        word_clean = (
            entry["word"]
            .replace("'", "\\'")
            .replace(":", "\\:")
            .replace(",", "\\,")
            .replace(".", "")
            .rstrip(".,!?;")
            .upper()
        )
        start = entry["start_s"]
        end = entry["end_s"]
        next_label = f"v_w{i}"

        filters.append(
            f"[{current_label}]drawtext="
            f"{font_arg}:"
            f"text='{word_clean}':"
            f"fontsize=92:"
            f"fontcolor=yellow:"
            f"bordercolor=black:"
            f"borderw=8:"
            f"shadowx=10:shadowy=10:shadowcolor=black@0.85:"
            f"x=(w-text_w)/2:"
            f"y={caption_y}:"
            f"enable='between(t,{start:.3f},{end:.3f})'[{next_label}]"
        )
        current_label = next_label

    # ── 4. Progress Bar Overlay ──
    # drawbox evaluates iw * t / duration per frame natively in FFmpeg (clamped >=1).
    filters.append(
        f"[{current_label}]drawbox="
        f"x=0:y=0:"
        f"w='max(1,min(iw,iw*t/{total_duration:.4f}))':"
        f"h=10:"
        f"color=yellow:"
        f"t=fill[v_prog]"
    )
    current_label = "v_prog"

    if niche == "bts":
        filters.append(
            f"[{current_label}]drawtext="
            f"{font_arg}:"
            "text='SUBSCRIBE FOR BTS STORIES':"
            "fontsize=42:fontcolor=white:borderw=3:bordercolor=black:"
            "box=1:boxcolor=0x2A164D@0.92:boxborderw=22:"
            "x=(w-text_w)/2:y=h*0.82:"
            f"enable='between(t,{max(0.0, total_duration - 3.5):.2f},{total_duration:.2f})'[v_follow]"
        )
        current_label = "v_follow"

    # ── 5. Subscribe Badge Popup (Last 4.5 seconds CTA) ──
    input_idx = 3 if background_music_exists else 2
    if subscribe_badge_exists:
        sub_start = max(0.0, total_duration - 4.5)
        filters.append(
            f"[{current_label}][{input_idx}:v]overlay="
            f"x=(W-w)/2:"
            f"y=H-h-180:"
            f"enable='between(t,{sub_start:.2f},{total_duration:.2f})'[v_sub]"
        )
        current_label = "v_sub"
        input_idx += 1

    # ── 6. Logo Bug Overlay ──
    if logo_exists:
        logo_margin = 28
        logo_size = 90
        filters.append(
            f"[{current_label}][{input_idx}:v]overlay="
            f"x={VIDEO_WIDTH - logo_size - logo_margin}:"
            f"y={VIDEO_HEIGHT - logo_size - logo_margin}:"
            f"format=auto[v_final]"
        )
        final_video_label = "v_final"
    else:
        filters.append(f"[{current_label}]null[v_final]")
        final_video_label = "v_final"

    if background_music_exists:
        filters.append(
            "[1:a]volume=1.0[voice];"
            "[2:a]volume=0.10[bg];"
            "[voice][bg]amix=inputs=2:duration=first:dropout_transition=2[a_final]"
        )
    else:
        filters.append("[1:a]volume=1.0[a_final]")
    final_audio_label = "a_final"

    return ";".join(filters), final_video_label, final_audio_label


def build_video(
    image_path: Path,
    audio_path: Path,
    vtt_path: Path,
    script_path: Path,
    output_path: Path,
    config: Optional[dict] = None,
) -> Path:
    """Build final 9:16 Shorts video with multi-clip visuals and Remotion graphics."""
    cfg = config or {}
    output_dir = output_path.parent
    output_dir.mkdir(parents=True, exist_ok=True)

    hook_text = "LUXURY REAL ESTATE"
    niche = "bts"
    if script_path.exists():
        with open(script_path, encoding="utf-8") as f:
            script_data = json.load(f)
            hook_text = script_data.get("hook_text", hook_text)
            niche = script_data.get("niche", "bts")

    hook_text_path = output_dir / "hook_text.txt"
    wrapped_hook = textwrap.fill(hook_text.upper(), width=18)
    with open(hook_text_path, "w", encoding="utf-8") as f:
        f.write(wrapped_hook)

    scenes_meta_path = output_dir / "scenes_meta.json"
    scenes_meta = []
    if scenes_meta_path.exists():
        with open(scenes_meta_path, encoding="utf-8") as f:
            scenes_meta = json.load(f).get("scenes", [])

    audio_meta_path = output_dir / "audio_meta.json"
    audio_duration = 20.0
    if audio_meta_path.exists():
        with open(audio_meta_path, encoding="utf-8") as f:
            ameta = json.load(f)
            audio_duration = ameta.get("duration_seconds", 20.0)

    total_duration = min(audio_duration + 0.5, 58.0)
    words = parse_vtt(vtt_path)
    font_path = cfg.get("caption_font", DEFAULT_FONT)

    music_dir = Path("assets/music")
    music_candidates = sorted(
        path for path in music_dir.glob("*")
        if path.is_file() and path.suffix.lower() in {".mp3", ".wav", ".m4a", ".aac"}
    ) if music_dir.exists() else []
    background_music = music_candidates[0] if music_candidates and niche != "bts" else None
    if background_music:
        logger.info(f"Using low-volume background track: {background_music.name}")

    badge_path = Path(SUBSCRIBE_BADGE_PATH)
    if not badge_path.exists():
        from src.generate_assets import ensure_assets
        ensure_assets()
    badge_enabled = badge_path.exists() and niche != "bts"

    logo_path = Path(cfg.get("logo_path", LOGO_PATH))

    if niche == "bts":
        # Smooth subtle zoom motion on the pre-composited frame, plus immediate
        # first-frame hook banner, high-contrast phrase captions, and progress bar.
        font_arg = _resolve_font_drawtext_arg(font_path)
        hook_path_escaped = str(hook_text_path.resolve()).replace("\\", "/").replace(":", "\\:")
        total_frames = max(30, int(round(total_duration * FPS)))

        bts_filters = [
            (
                f"[0:v]zoompan=z='min(zoom+0.0005,1.06)':d={total_frames}:"
                f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps={FPS},setsar=1[v_comp]"
            ),
            (
                f"[v_comp]drawtext={font_arg}:"
                "text='BTS SPOTLIGHT':fontsize=30:fontcolor=white:"
                "box=1:boxcolor=0x2A164D@0.88:boxborderw=14:"
                "x=48:y=56[v_brand]"
            ),
            (
                f"[v_brand]drawtext={font_arg}:"
                f"textfile='{hook_path_escaped}':fontsize=74:fontcolor=white:"
                "bordercolor=black:borderw=7:shadowx=5:shadowy=5:shadowcolor=black@0.85:"
                "box=1:boxcolor=0x1B0B33@0.72:boxborderw=16:"
                "x=(w-text_w)/2:y=140:enable='between(t,0,2.6)'[v_hook]"
            ),
        ]

        current_label = "v_hook"
        caption_y = int(VIDEO_HEIGHT * 0.76)
        for i, entry in enumerate(words):
            word_clean = (
                entry["word"]
                .replace("\\", "\\\\")
                .replace("'", "\u2019")
                .replace(":", "\\:")
                .replace(",", "\\,")
                .replace("%", "\\%")
                .strip()
                .upper()
            )
            if not word_clean:
                continue
            start = entry["start_s"]
            end = entry["end_s"]
            next_label = f"v_w{i}"
            bts_filters.append(
                f"[{current_label}]drawtext={font_arg}:"
                f"text='{word_clean}':fontsize=64:fontcolor=yellow:"
                "bordercolor=black:borderw=7:shadowx=6:shadowy=6:shadowcolor=black@0.85:"
                "box=1:boxcolor=0x000000@0.50:boxborderw=12:"
                f"x=(w-text_w)/2:y={caption_y}:enable='between(t,{start:.3f},{end:.3f})'[{next_label}]"
            )
            current_label = next_label

        bts_filters.append(
            f"[{current_label}]drawbox=x=0:y=0:w='max(1,min(iw,iw*t/{total_duration:.4f}))':h=10:color=0xA855F7:t=fill[v_final]"
        )
        bts_filters.append("[1:a]anull[a_final]")
        filter_str = ";".join(bts_filters)
        final_v_label, final_a_label = "v_final", "a_final"
    else:
        filter_str, final_v_label, final_a_label = _build_filter_complex(
            words=words,
            total_duration=total_duration,
            hook_text_path=hook_text_path,
            font_path=font_path,
            scenes_meta=scenes_meta,
            subscribe_badge_exists=badge_enabled,
            logo_exists=logo_path.exists(),
            niche=niche,
            background_music_exists=background_music is not None,
        )

    # Render only assets selected for this run, rather than stale files left in
    # the output directory. BTS uses its selected article photo for the full
    # video; other niches may use a timed scene slideshow.
    scene_files = []
    seen_scene_paths = set()
    for scene in scenes_meta:
        if scene.get("media_type", "image") != "image":
            continue
        scene_path = Path(scene.get("media_path", ""))
        if not scene_path.is_file():
            continue
        resolved_scene_path = scene_path.resolve()
        if resolved_scene_path in seen_scene_paths:
            continue
        seen_scene_paths.add(resolved_scene_path)
        scene_files.append(scene_path)
    if not scene_files and niche != "bts":
        scene_files = sorted((output_dir / "scenes").glob("scene_*.jpg"))
    primary_image = image_path
    if not primary_image.exists():
        if scene_files:
            primary_image = scene_files[0]
        else:
            from src.fetch_content import create_fallback_scene_image
            primary_image = create_fallback_scene_image(hook_text, "BTS", output_dir / "default_visual.jpg")

    concat_file = None
    if len(scene_files) > 1 and niche != "bts":
        concat_file = output_dir / "scenes_concat.txt"
        dur = max(1.0, total_duration / len(scene_files))
        with open(concat_file, "w", encoding="utf-8") as f:
            for sc in scene_files:
                f.write(f"file '{sc.resolve().as_posix()}'\n")
                f.write(f"duration {dur:.3f}\n")
            # Concat demuxer requires repeating the final entry
            f.write(f"file '{scene_files[-1].resolve().as_posix()}'\n")
        logger.info(f"Generated multi-scene slideshow concat list -> {concat_file} ({len(scene_files)} images, {dur:.2f}s each)")

    # Write filtergraph to a temp script file.
    # -filter_complex_script avoids:
    #   (a) command-line length limits with 40+ chained drawtext filters
    #   (b) shell-escaping issues causing 'Error parsing global options' (code 234)
    import tempfile
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", delete=False, encoding="utf-8"
    ) as fcs:
        fcs.write(filter_str)
        filter_script_path = fcs.name
    logger.info(f"Filter script -> {filter_script_path} ({len(filter_str)} chars)")

    if concat_file and concat_file.exists():
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_file.resolve()),
            "-i", str(audio_path.resolve()),
        ]
    elif niche == "bts":
        bts_base = _prepare_bts_base_frame(primary_image, output_dir / "bts_base_frame.jpg")
        cmd = [
            "ffmpeg", "-y",
            "-i", str(bts_base.resolve()),
            "-i", str(audio_path.resolve()),
        ]
    else:
        cmd = [
            "ffmpeg", "-y",
            "-loop", "1", "-i", str(primary_image.resolve()),
            "-i", str(audio_path.resolve()),
        ]

    if background_music:
        cmd += ["-stream_loop", "-1", "-i", str(background_music.resolve())]

    # Keep input indexes in sync with the filter graph.
    if badge_enabled:
        cmd += ["-i", str(badge_path.resolve())]

    if logo_path.exists():
        cmd += ["-i", str(logo_path.resolve())]

    # Use -filter_complex_script when supported (FFmpeg <=7), else pass -filter_complex
    # directly (FFmpeg 8/9+ removed -filter_complex_script) or -/filter_complex.
    help_res = subprocess.run(["ffmpeg", "-hide_banner", "-h", "long"], capture_output=True, text=True)
    if "filter_complex_script" in (help_res.stdout + help_res.stderr):
        filter_args = ["-filter_complex_script", filter_script_path]
    elif len(filter_str) < 28000:
        filter_args = ["-filter_complex", filter_str]
    else:
        filter_args = ["-/filter_complex", filter_script_path]

    cmd += [
        *filter_args,
        "-map", f"[{final_v_label}]",
        "-map", f"[{final_a_label}]",
        "-t", str(total_duration),
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "23",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "44100",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        "-r", str(FPS),
        str(output_path.resolve()),
    ]

    logger.info("Executing FFmpeg Video Compositor...")
    res = subprocess.run(cmd, capture_output=True, text=True)

    # Clean up temp filter script
    try:
        os.unlink(filter_script_path)
    except OSError:
        pass

    if res.returncode != 0:
        diagnostic_lines = []
        for line in res.stderr.splitlines():
            if len(line) > 1000:
                if not re.search(r"error|invalid|failed|unable|no such|not found", line, re.I):
                    continue
                line = f"{line[:350]} ... [long FFmpeg line truncated] ... {line[-350:]}"
            diagnostic_lines.append(line)
        diagnostics = "\n".join(diagnostic_lines[-40:]) or res.stderr[-3000:]
        logger.error(f"FFmpeg diagnostics:\n{diagnostics}")
        raise RuntimeError(f"FFmpeg failed with code {res.returncode}")

    size_mb = output_path.stat().st_size / (1024 * 1024)
    logger.info(f"Viral Short built successfully -> {output_path} ({size_mb:.1f} MB, {total_duration:.1f}s)")
    return output_path


def _dry_run(output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(b"\x00" * 1024)
    logger.info(f"DRY RUN — placeholder video file created -> {output_path}")
    return output_path


def main():
    parser = argparse.ArgumentParser(description="Build Remotion-style YouTube Short video.")
    parser.add_argument("--image", default="output/apod_image.jpg")
    parser.add_argument("--audio", default="output/narration.mp3")
    parser.add_argument("--vtt", default="output/narration.vtt")
    parser.add_argument("--script", default="output/script.json")
    parser.add_argument("--output", default="output/final_video.mp4")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    output_path = Path(args.output)

    if args.dry_run:
        _dry_run(output_path)
        print(json.dumps({"video_path": str(output_path), "dry_run": True}, indent=2))
        return

    res_path = build_video(
        image_path=Path(args.image),
        audio_path=Path(args.audio),
        vtt_path=Path(args.vtt),
        script_path=Path(args.script),
        output_path=output_path,
    )
    print(json.dumps({"video_path": str(res_path)}, indent=2))


if __name__ == "__main__":
    main()

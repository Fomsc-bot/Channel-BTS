"""
main.py — Viral YouTube Shorts Pipeline Orchestrator

Integrates MoneyPrinterTurbo (viral script hooks, sentence keyword alignment,
multi-clip stock video fetching, background audio ducking) and Remotion (dynamic
karaoke captions, subscriber conversion badge overlay, video progress bars).

Usage:
    python main.py                           # Default Real Estate Niche
    python main.py --niche real_estate       # Luxury Mansions & Real Estate Secrets
    python main.py --niche space             # NASA / Astronomy / Deep Space Facts
    python main.py --dry-run                 # End-to-end dry run (no API calls)
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# ── Logging setup ─────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("ViralShorts.Orchestrator")

# ── Pipeline Imports ──────────────────────────────────────────────────────────
from src.generate_assets import ensure_assets
from src.generate_script import generate_viral_script, get_fallback_script
from src.fetch_content import fetch_multi_scene_content, save_json, fetch_apod, fetch_bts_articles, record_bts_article_used
from src.generate_audio import generate_audio
from src.build_video import build_video, create_short_thumbnail
from src.generate_metadata import generate_metadata
from src.upload_video import upload_to_youtube
from src.agents.pre_publish_agent import PrePublishAgent
from src.agents.strategy_store import load_strategy, mark_priority_topic_consumed, pop_priority_topic


def banner(msg: str) -> None:
    width = 65
    logger.info("=" * width)
    logger.info(f"  {msg}")
    logger.info("=" * width)


def main(
    dry_run: bool = False,
    niche: str = "bts",
    topic: str = None,
    date: str = None,
) -> None:
    start_time = datetime.now(timezone.utc)
    ensure_assets()

    banner("💜 BTS SPOTLIGHT — VIRAL YOUTUBE SHORTS PIPELINE")
    logger.info(
        f"Mode: {'DRY RUN' if dry_run else 'PRODUCTION'} | "
        f"Niche: {niche.upper()} | "
        f"Topic: {topic or 'Auto-generated Viral Topic'}"
    )

    output_dir = Path("output")
    output_dir.mkdir(exist_ok=True)

    strategy = load_strategy()
    pending_priority = pop_priority_topic(strategy)
    effective_topic = topic or (pending_priority.get("topic") if pending_priority else None)

    # ── Step 1: Generate Script (MoneyPrinterTurbo Hook Engine) ───────────────
    banner("Step 1/7 — Generating Viral Script & Sentence Keywords")
    if dry_run:
        from src.generate_script import _DRY_RUN_SCRIPT as script_data
        save_json(script_data, output_dir / "script.json")
        logger.info("DRY RUN: Using fixture script data.")
    else:
        source_content = None
        script_data = None
        if niche == "bts":
            candidates = fetch_bts_articles(output_dir, max_age_days=30)[:12]
            if not candidates:
                raise RuntimeError("No unused BTS RSS story with a downloadable image was found in the last 30 days.")

            # Prioritize RSS stories matching audience-demanded priority topics from Agent 2
            if effective_topic:
                topic_tokens = {w.lower() for w in effective_topic.split() if len(w) > 3}
                candidates.sort(
                    key=lambda c: sum(
                        1 for tok in topic_tokens
                        if tok in f"{c.get('title', '')} {c.get('description', '')}".lower()
                    ),
                    reverse=True,
                )

            last_error = None
            for index, candidate in enumerate(candidates, start=1):
                try:
                    candidate_script = generate_viral_script(
                        niche=niche, topic=topic, source_content=candidate
                    )
                except Exception as error:
                    last_error = error
                    logger.warning(f"BTS script failed for this story; trying the next candidate: {error}")
                    continue

                source_content = candidate
                script_data = candidate_script
                record_bts_article_used(output_dir, candidate)
                save_json(source_content, output_dir / "article.json")
                logger.info(f"Article fetched: {source_content['title'][:60]}")
                logger.info(f"Source: {source_content.get('article_url', '')[:60]}")
                break

            if script_data is None:
                raise RuntimeError(
                    f"No BTS source produced a valid script after trying {len(candidates)} candidates. "
                    f"Last error: {last_error}"
                )

        elif niche == "space":
            nasa_key = os.environ.get("NASA_API_KEY") or "DEMO_KEY"
            try:
                source_content = fetch_apod(nasa_key, output_dir, date=date)
                save_json(source_content, output_dir / "apod.json")
            except Exception as e:
                logger.warning(f"NASA APOD fetch fallback: {e}")

        if niche != "bts":
            script_data = generate_viral_script(
                niche=niche, topic=topic, source_content=source_content
            )
        if niche == "bts" and source_content:
            script_data["source_url"] = source_content.get("article_url")
            script_data["source_publisher"] = source_content.get("source")
            script_data["source_title"] = source_content.get("title")
            script_data["source_published_at"] = source_content.get("published_at")
        save_json(script_data, output_dir / "script.json")

    logger.info(f"✅ Step 1 complete. Script ({script_data.get('word_count', '?')} words):")
    logger.info(f"   Hook: '{script_data.get('hook_text', '')}'")

    # ── Step 2: Fetch Multi-Clip Visual Content (Pexels / Stock Media) ────────
    banner("Step 2/6 — Fetching Multi-Clip Visual Assets (Pexels API)")
    if dry_run:
        from src.fetch_content import _DRY_RUN_SCENES as scenes_data
        save_json({"scenes": scenes_data}, output_dir / "scenes_meta.json")
        for sc in scenes_data:
            from src.fetch_content import create_fallback_scene_image
            create_fallback_scene_image(sc["text"], sc["keyword"], Path(sc["media_path"]))
        logger.info("DRY RUN: Using fixture scenes visual assets.")
    else:
        scenes_data = fetch_multi_scene_content(script_data, output_dir, source_content=source_content)
    logger.info(f"✅ Step 2 complete. Fetched {len(scenes_data)} visual clips.")

    # ── Step 3: Generate Audio & WebVTT Karaoke Timestamps ────────────────────
    banner("Step 3/6 — Generating Speech Audio & Karaoke Timestamps")
    if dry_run:
        from src.generate_audio import _dry_run as audio_dry_run
        audio_meta = audio_dry_run(output_dir)
        logger.info("DRY RUN: Placeholder audio created.")
    else:
        audio_meta = generate_audio(
            script_path=output_dir / "script.json",
            output_dir=output_dir,
        )
    logger.info(f"✅ Step 3 complete. Audio duration: {audio_meta.get('duration_seconds', '?')}s")

    # ── Step 4: Build Video (Remotion Motion Graphics Compositor) ─────────────
    banner("Step 4/6 — Compositing Remotion Motion Graphics 9:16 Video")
    video_output = output_dir / "final_video.mp4"
    if dry_run:
        from src.build_video import _dry_run as video_dry_run
        video_path = video_dry_run(video_output)
        logger.info("DRY RUN: Placeholder video created.")
    else:
        # Resolve the primary image: article image (BTS), APOD image (space), or first scene
        if source_content and source_content.get("local_image_path"):
            primary_image = Path(source_content["local_image_path"])
        elif (output_dir / "apod_image.jpg").exists():
            primary_image = output_dir / "apod_image.jpg"
        elif (output_dir / "article_image.jpg").exists():
            primary_image = output_dir / "article_image.jpg"
        else:
            primary_image = output_dir / "scenes" / "scene_0.jpg"

        video_path = build_video(
            image_path=primary_image,
            audio_path=output_dir / "narration.mp3",
            vtt_path=output_dir / "narration.vtt",
            script_path=output_dir / "script.json",
            output_path=video_output,
        )
    logger.info(f"✅ Step 4 complete. Video: {video_path}")

    # ── Step 5: Generate Viral Metadata & Pinned Comment ──────────────────────
    banner("Step 5/6 — Generating Source-Linked Metadata")
    if dry_run:
        from src.generate_metadata import _DRY_RUN_METADATA as metadata
        save_json(metadata, output_dir / "metadata.json")
    else:
        metadata = generate_metadata(script_data)
        save_json(metadata, output_dir / "metadata.json")
    logger.info(f"✅ Step 5 complete. Title: '{metadata.get('title', '')}'")

    # ── Step 6: Pre-Publish Quality & Virality Gatekeeper Agent ──────────────
    banner("Step 6/7 — Pre-Publish Quality & Virality Gatekeeper Agent")
    thumbnail_path = None
    if not dry_run:
        thumbnail_path = create_short_thumbnail(
            image_path=primary_image,
            title=script_data.get("hook_text") or metadata.get("title", ""),
            output_path=output_dir / "shorts_thumbnail.jpg",
        )

    gate_agent = PrePublishAgent(mode="shorts", dry_run=dry_run)
    audit_report = gate_agent.run_gate(
        script_path=output_dir / "script.json",
        metadata_path=output_dir / "metadata.json",
        audio_path=output_dir / "narration.mp3",
        vtt_path=output_dir / "narration.vtt",
        video_path=video_output,
        thumbnail_path=thumbnail_path,
        regenerate_audio_fn=None if dry_run else (lambda: generate_audio(output_dir / "script.json", output_dir)),
        rebuild_video_fn=None if dry_run else (lambda: build_video(
            image_path=primary_image,
            audio_path=output_dir / "narration.mp3",
            vtt_path=output_dir / "narration.vtt",
            script_path=output_dir / "script.json",
            output_path=video_output,
        )),
        rebuild_thumbnail_fn=None if dry_run else (lambda: create_short_thumbnail(
            image_path=primary_image,
            title=json.loads((output_dir / "script.json").read_text(encoding="utf-8")).get("hook_text")
            or json.loads((output_dir / "metadata.json").read_text(encoding="utf-8")).get("title", ""),
            output_path=output_dir / "shorts_thumbnail.jpg",
        )),
        audit_output_path=output_dir / "pre_publish_audit.json",
    )
    if audit_report["status"] == "BLOCKED":
        raise RuntimeError(
            "PrePublishAgent blocked upload due to quality failures: "
            + "; ".join(audit_report.get("critical_failures", []))
        )
    # Reload potentially upgraded metadata before upload
    metadata = json.loads((output_dir / "metadata.json").read_text(encoding="utf-8"))

    # ── Step 7: Upload to YouTube ─────────────────────────────────────────────
    banner("Step 7/7 — Uploading Video")
    upload_result = upload_to_youtube(
        video_path=video_output,
        metadata=metadata,
        dry_run=dry_run,
        thumbnail_path=thumbnail_path,
    )
    save_json(upload_result, output_dir / "upload_result.json")
    if not dry_run and not upload_result.get("dry_run") and pending_priority:
        mark_priority_topic_consumed(pending_priority.get("topic", ""))
    logger.info(f"✅ Step 7 complete. Video ID: {upload_result.get('video_id', 'N/A')}")
    logger.info(f"   URL: {upload_result.get('video_url', 'N/A')}")

    # ── Summary ───────────────────────────────────────────────────────────────
    elapsed = (datetime.now(timezone.utc) - start_time).total_seconds()
    banner("🎉 VIRAL PIPELINE COMPLETED SUCCESSFULLY")
    logger.info(f"Total time:  {elapsed:.1f}s")
    logger.info(f"Niche:       {niche.upper()}")
    logger.info(f"Title:       {metadata.get('title', '')}")
    logger.info(f"Video URL:   {upload_result.get('video_url', 'N/A')}")
    logger.info(f"Viewer prompt:  {metadata.get('viewer_prompt', 'N/A')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Viral YouTube Shorts Pipeline Orchestrator")
    parser.add_argument("--dry-run", action="store_true", help="Run end-to-end dry run without API calls")
    parser.add_argument("--niche", default="bts", choices=["bts", "real_estate", "space"], help="Content niche")
    parser.add_argument("--topic", default=None, help="Specific topic prompt")
    parser.add_argument("--date", default=None, help="APOD date for space niche (YYYY-MM-DD)")
    args = parser.parse_args()

    try:
        main(dry_run=args.dry_run, niche=args.niche, topic=args.topic, date=args.date)
    except Exception as e:
        logger.exception(f"❌ PIPELINE FAILED: {e}")
        sys.exit(1)

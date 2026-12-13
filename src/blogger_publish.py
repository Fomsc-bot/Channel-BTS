"""
blogger_publish.py — Automated AdSense-Compliant Google Blogger Publisher.

Researches recent BTS news (or uses a custom topic), generates an original
long-form editorial article (750-1,100+ words), validates Google AdSense
content & monetization policy compliance, synthesizes optional MP3 audio,
embeds an interactive "Listen to This Article" + "Read Full Article" +
"Read Also" HTML layout, and publishes to Google Blogger via Blogger API v3.

Also includes `--setup-pages` to automatically create the AdSense-required
Privacy Policy, About, Contact, and Disclaimer pages on the blog.

Usage:
    python src/blogger_publish.py --dry-run
    python src/blogger_publish.py --publish
    python src/blogger_publish.py --draft --topic "Jungkook Golden Milestone"
    python src/blogger_publish.py --setup-pages
"""

import argparse
import asyncio
import base64
import html
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# Ensure repository root is importable when invoked as `python src/blogger_publish.py`
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.agents.llm_client import call_free_llm_json, has_any_llm_key
from src.fetch_content import fetch_bts_articles, record_bts_article_used

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("blogger_publish")

# ── Constants & AdSense Guardrails ─────────────────────────────────────────────
MIN_ADSENSE_WORDS = 600

PROHIBITED_PATTERNS = [
    r"\bclick\s+(?:on\s+)?(?:the\s+)?ads?\b",
    r"\bsupport\s+us\s+by\s+clicking\b",
    r"\bfull\s+lyrics\s*:",
    r"\bdownload\s+free\s+mp3\b",
    r"\bleaked\s+album\b",
    r"\bdating\s+rumor\b",
    r"\bscandal\b",
]

ARTICLE_SYSTEM_PROMPT = """You are a senior music & culture journalist writing for "BTS Spotlight", an independent editorial blog dedicated to BTS (RM, Jin, SUGA, j-hope, Jimin, V, Jungkook) and global pop music culture.

Your mission is to write an ORIGINAL, high-value, long-form editorial article that strictly complies with Google AdSense Publisher Policies:
1. Originality & Depth: Write 750–1,050 words of original analysis, musical/chart context, and cultural insight. NEVER copy-paste or lightly paraphrase source text.
2. Accuracy & Attribution: Ground facts in the provided source summary without inventing fake quotes, statistics, or rumors.
3. Family-Safe & Brand-Safe: Zero hate speech, zero harassment, zero adult/violent content, zero unverified dating/gossip rumors, and zero defamatory claims.
4. Copyright Safe: NEVER include full song lyrics or encourage unauthorized downloads/streams.
5. AdSense Safe: NEVER mention advertisements or ask readers to click ads. Avoid sensationalized/misleading clickbait.
6. Dual-Mode Friendly: Provide both rich structured reading sections AND a clean, natural spoken-word `listen_script` (no URLs, no markdown, no symbols) so visitors can listen to the article comfortably.

Return valid JSON matching the exact schema."""

ARTICLE_USER_TEMPLATE = """Write an original, AdSense-compliant long-form BTS editorial article.

Topic / Headline Seed: {topic}
Source Outlet: {source_name}
Source Summary: {source_summary}
Source URL: {source_url}

Requirements:
- Title: 55–75 characters, clear and engaging without misleading clickbait.
- meta_description: 135–160 characters summarizing the article for search engines.
- labels: 3–5 relevant Blogger tags (e.g., ["BTS", "BTS Updates", "K-Pop", "Music"]).
- summary_bullets: 3 concise key takeaways.
- sections: 4–5 detailed sections, each with a clear `heading` and 2–3 substantial `paragraphs` (total article body must be at least 750 words).
- faq: 2–3 helpful reader Q&As (`question`, `answer`) adding extra context.
- listen_script: A smooth, natural spoken narration of the article (~250–400 words) suitable for audio playback."""

_DRY_RUN_ARTICLE: Dict[str, Any] = {
    "title": "How BTS Continues to Shape Global Pop Culture and Streaming Milestones",
    "meta_description": "An editorial look at how BTS and ARMY continue to set global streaming benchmarks and influence modern pop music culture.",
    "labels": ["BTS", "BTS ARMY", "K-Pop", "Music Analysis"],
    "summary_bullets": [
        "BTS's solo and group catalog continues to sustain strong global streaming momentum across major charts.",
        "Consistent musical storytelling and fan community engagement set the group apart in modern pop.",
        "Long-form cultural impact extends beyond chart peaks into live performance and global collaboration.",
    ],
    "sections": [
        {
            "heading": "Why BTS's Streaming Longevity Stands Out",
            "paragraphs": [
                "In an era where viral tracks often spike for a single weekend before disappearing from global playlists, BTS's catalog demonstrates remarkable staying power. Across both group releases and individual member projects, listeners continue returning to albums that blend pop, hip-hop, R&B, and introspective lyricism.",
                "Part of that longevity comes from how each era is built around a cohesive narrative. Rather than chasing short-lived production trends, the group consistently pairs accessible melodies with personal themes of resilience, youth, and self-reflection. That combination gives both longtime ARMY members and casual listeners reasons to revisit older tracks alongside newer releases.",
                "Streaming platforms also reward catalogs with deep replay value. When new listeners discover a standout track, they frequently explore full albums such as Love Yourself, Map of the Soul, and Proof, turning a single listen into hours of sustained engagement.",
            ],
        },
        {
            "heading": "The Role of Solo Eras in Expanding the Group's Reach",
            "paragraphs": [
                "Over the past few years, individual releases from RM, Jin, SUGA, j-hope, Jimin, V, and Jungkook have highlighted how diverse the seven members' artistic identities truly are. From introspective indie and alternative hip-hop to polished stadium pop and jazz-inflected ballads, each solo project has introduced new audiences to the wider BTS discography.",
                "Instead of fragmenting the fanbase, this creative variety has strengthened it. Listeners who discover a solo single on a global pop playlist frequently explore earlier group albums, creating a continuous cycle of discovery that keeps catalog streams elevated year-round.",
                "Music critics have also noted how each member's solo work reflects distinct production choices and vocal textures, proving that BTS's collaborative strength is built on seven individually capable artists.",
            ],
        },
        {
            "heading": "ARMY's Community Culture and Chart Momentum",
            "paragraphs": [
                "No analysis of BTS's global footprint is complete without recognizing the organization and enthusiasm of ARMY. Fan communities around the world translate interviews, archive concert history, and celebrate milestone anniversaries with charitable projects and listening parties.",
                "This grassroots engagement transforms routine release weeks into shared cultural moments. When a milestone is reached on Spotify, Billboard, or YouTube, it reflects both broad public appeal and a dedicated audience that values the artistry behind the music.",
                "Beyond streaming numbers, community-led initiatives such as fan translations and educational music breakdowns help international audiences understand the wordplay, literary references, and cultural nuances woven into BTS's lyrics.",
            ],
        },
        {
            "heading": "What Listeners Can Expect Next",
            "paragraphs": [
                "Looking ahead, the interplay between solo artistry and BTS's collective legacy remains one of the most closely watched storylines in global entertainment. Fans continue celebrating new music, documentary releases, and archival performances while anticipating future group chapters.",
                "For anyone following modern pop music, BTS's trajectory offers a clear lesson: authenticity, disciplined performance, and genuine respect for listeners create an artistic bond that endures across languages and borders.",
                "Whether you prefer listening to audio commentary on the go or reading in-depth analysis, following BTS's evolving discography offers a rewarding window into how contemporary global pop continues to grow.",
            ],
        },
    ],
    "faq": [
        {
            "question": "Why does BTS's music perform well across different global markets?",
            "answer": "BTS combines high-level production, emotionally relatable themes, and memorable choreography, allowing their music to connect with listeners regardless of language.",
        },
        {
            "question": "Can visitors listen to BTS Spotlight articles instead of reading?",
            "answer": "Yes. Every BTS Spotlight article includes an interactive Listen button at the top of the page as well as the complete written breakdown below.",
        },
    ],
    "listen_script": (
        "Welcome to BTS Spotlight. Today we are looking at how BTS continues to shape global pop culture "
        "and maintain remarkable streaming longevity. In an era where viral songs often fade after a single weekend, "
        "BTS's group and solo catalog keeps attracting listeners worldwide. Through cohesive storytelling and distinct "
        "solo projects from RM, Jin, SUGA, j-hope, Jimin, V, and Jungkook, new fans continually discover the wider "
        "discography. Combined with ARMY's supportive global community, BTS's music remains a defining force in modern pop."
    ),
}


# ── Credentials & Blogger Client ───────────────────────────────────────────────

def _get_blogger_service():
    """
    Build Google Blogger API v3 service from BLOGGER_CREDENTIALS_JSON
    (or fall back to YOUTUBE_CREDENTIALS_JSON if it includes the blogger scope).
    """
    from google.oauth2.credentials import Credentials

    creds_b64 = (
        os.environ.get("BLOGGER_CREDENTIALS_JSON", "").strip()
        or os.environ.get("YOUTUBE_CREDENTIALS_JSON", "").strip()
    )
    if not creds_b64:
        logger.error(
            "Set BLOGGER_CREDENTIALS_JSON to the base64-encoded OAuth credentials generated "
            "by src/setup_oauth.py. A downloaded client_secret_*.json file alone is not enough."
        )
        return None

    try:
        decoded = base64.b64decode(creds_b64).decode("utf-8")
        creds_data = json.loads(decoded)
    except Exception as e:
        logger.error(f"Failed to decode Blogger credentials JSON: {e}")
        return None

    if "refresh_token" in creds_data:
        inner = dict(creds_data)
    elif "installed" in creds_data:
        inner = dict(creds_data["installed"])
        inner["refresh_token"] = creds_data.get("refresh_token", inner.get("refresh_token"))
    elif "web" in creds_data:
        inner = dict(creds_data["web"])
        inner["refresh_token"] = creds_data.get("refresh_token", inner.get("refresh_token"))
    else:
        logger.error("Cannot determine credential structure in Blogger credentials.")
        return None

    if not inner.get("refresh_token"):
        logger.error(
            "No refresh_token found. The Google Cloud client_secret_*.json file only contains "
            "OAuth client settings; run src/setup_oauth.py --blogger-only to authorize Blogger "
            "and generate BLOGGER_CREDENTIALS_JSON."
        )
        return None

    scopes = creds_data.get("scopes", [])
    if scopes and "https://www.googleapis.com/auth/blogger" not in scopes:
        logger.error(
            "OAuth credentials do not include the Blogger scope. Generate a separate "
            "BLOGGER_CREDENTIALS_JSON with src/setup_oauth.py --blogger-only."
        )
        return None

    credentials = Credentials(
        token=inner.get("access_token"),
        refresh_token=inner["refresh_token"],
        client_id=inner.get("client_id"),
        client_secret=inner.get("client_secret"),
        token_uri=inner.get("token_uri", "https://oauth2.googleapis.com/token"),
    )
    return build("blogger", "v3", credentials=credentials)


def _get_blog_info(blogger, blog_id: str) -> Dict[str, str]:
    """Fetch blog name and URL for policy pages and metadata."""
    try:
        blog = blogger.blogs().get(blogId=blog_id).execute()
        return {
            "id": blog.get("id", blog_id),
            "name": blog.get("name", "BTS Spotlight"),
            "url": blog.get("url", ""),
        }
    except HttpError as e:
        logger.warning(f"Could not fetch blog metadata for {blog_id}: {e}")
        return {"id": blog_id, "name": "BTS Spotlight", "url": ""}


def _fetch_related_posts(blogger, blog_id: str, max_results: int = 3) -> List[Dict[str, str]]:
    """Fetch recent published posts on the blog for the 'Read Also' section."""
    if blogger is None or not blog_id:
        return []
    try:
        resp = blogger.posts().list(
            blogId=blog_id,
            maxResults=max_results,
            status="LIVE",
            fetchBodies=False,
        ).execute()
        posts = []
        for item in resp.get("items", []):
            if item.get("title") and item.get("url"):
                posts.append({"title": item["title"], "url": item["url"]})
        return posts
    except HttpError as e:
        logger.warning(f"Could not fetch related posts for Read Also section: {e}")
        return []


# ── Article Generation & AdSense Validation ────────────────────────────────────

def _count_article_words(article: Dict[str, Any]) -> int:
    """Count total readable words across summary, sections, and FAQ."""
    parts: List[str] = [str(article.get("title", ""))]
    parts.extend(str(b) for b in article.get("summary_bullets", []))
    for sec in article.get("sections", []):
        parts.append(str(sec.get("heading", "")))
        parts.extend(str(p) for p in sec.get("paragraphs", []))
    for qa in article.get("faq", []):
        parts.append(str(qa.get("question", "")))
        parts.append(str(qa.get("answer", "")))
    return len(" ".join(parts).split())


def validate_adsense_compliance(
    article: Dict[str, Any],
    history_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Validate that the generated article meets Google AdSense content & quality rules.
    Returns {"compliant": bool, "word_count": int, "issues": list[str]}.
    """
    issues: List[str] = []
    word_count = _count_article_words(article)

    if word_count < MIN_ADSENSE_WORDS:
        issues.append(
            f"Thin content: {word_count} words (minimum {MIN_ADSENSE_WORDS} words required for AdSense)."
        )

    if not article.get("title") or len(article["title"].strip()) < 15:
        issues.append("Title is missing or too short.")

    if len(article.get("sections", [])) < 3:
        issues.append("Article must have at least 3 structured editorial sections.")

    full_text = " ".join(
        [article.get("title", ""), article.get("listen_script", "")]
        + [p for s in article.get("sections", []) for p in s.get("paragraphs", [])]
    )
    for pattern in PROHIBITED_PATTERNS:
        if re.search(pattern, full_text, flags=re.IGNORECASE):
            issues.append(f"Prohibited AdSense pattern detected: {pattern}")

    if history_path and history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
            norm_title = article.get("title", "").strip().lower()
            for row in history.get("posts", []):
                if row.get("title", "").strip().lower() == norm_title:
                    issues.append("Duplicate article title already published in blogger_history.json.")
                    break
        except (OSError, ValueError):
            pass

    return {
        "compliant": len(issues) == 0,
        "word_count": word_count,
        "issues": issues,
    }


def generate_blogger_article(
    topic: str,
    source_item: Optional[Dict[str, Any]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Generate an original, AdSense-compliant long-form BTS article via free LLMs."""
    if dry_run and not has_any_llm_key():
        logger.info("DRY RUN without LLM keys: using built-in editorial fixture article.")
        return dict(_DRY_RUN_ARTICLE)

    if not has_any_llm_key():
        raise EnvironmentError("Neither GROQ_API_KEY nor GEMINI_API_KEY is set.")

    source_name = (source_item or {}).get("source", "BTS Editorial Research")
    source_summary = (source_item or {}).get("description", topic)
    source_url = (source_item or {}).get("article_url", "")

    user_prompt = ARTICLE_USER_TEMPLATE.format(
        topic=topic,
        source_name=source_name,
        source_summary=str(source_summary)[:800],
        source_url=source_url or "N/A",
    )

    schema = {
        "name": "blogger_article",
        "schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "meta_description": {"type": "string"},
                "labels": {"type": "array", "items": {"type": "string"}},
                "summary_bullets": {"type": "array", "items": {"type": "string"}},
                "sections": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "heading": {"type": "string"},
                            "paragraphs": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["heading", "paragraphs"],
                        "additionalProperties": False,
                    },
                },
                "faq": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "answer": {"type": "string"},
                        },
                        "required": ["question", "answer"],
                        "additionalProperties": False,
                    },
                },
                "listen_script": {"type": "string"},
            },
            "required": [
                "title",
                "meta_description",
                "labels",
                "summary_bullets",
                "sections",
                "faq",
                "listen_script",
            ],
            "additionalProperties": False,
        },
    }

    article = call_free_llm_json(
        system_prompt=ARTICLE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        json_schema=schema,
        temperature=0.6,
        max_tokens=4096,
    )
    compliance = validate_adsense_compliance(article)
    if not compliance["compliant"]:
        logger.warning(
            "Generated Blogger article failed validation (%s); requesting one complete rewrite.",
            "; ".join(compliance["issues"]),
        )
        retry_prompt = (
            user_prompt
            + "\n\nThe previous draft did not meet the requirements. Rewrite the COMPLETE article. "
            "The body must contain at least 750 words across at least four detailed sections, "
            "with at least two substantial paragraphs per section. Include the requested takeaways, "
            "FAQ, and narration. Do not invent facts; if the source summary is brief, provide "
            "clearly framed analysis and background rather than unsupported claims."
        )
        article = call_free_llm_json(
            system_prompt=ARTICLE_SYSTEM_PROMPT,
            user_prompt=retry_prompt,
            json_schema=schema,
            temperature=0.5,
            max_tokens=4096,
        )
    return article


# ── Audio Synthesis & Interactive Listen+Read HTML ─────────────────────────────

def synthesize_article_audio(listen_script: str, mp3_path: Path) -> bool:
    """Synthesize spoken MP3 audio for the article using free edge-tts."""
    text = (listen_script or "").strip()
    if not text:
        return False

    try:
        import edge_tts

        async def _run():
            communicate = edge_tts.Communicate(text, voice="en-US-AvaNeural", rate="+4%")
            await communicate.save(str(mp3_path))

        asyncio.run(_run())
        logger.info(f"🔊 Synthesized article audio MP3 -> {mp3_path}")
        return mp3_path.exists() and mp3_path.stat().st_size > 0
    except Exception as exc:
        logger.warning(f"Optional MP3 synthesis skipped ({exc}); browser Listen player still works.")
        return False


def build_blogger_post_html(
    article: Dict[str, Any],
    source_item: Optional[Dict[str, Any]] = None,
    related_posts: Optional[List[Dict[str, str]]] = None,
    audio_url: str = "",
) -> str:
    """
    Build clean, responsive, AdSense-friendly Blogger HTML featuring:
      1. Interactive "Listen to This Article" audio bar (Play/Pause/Stop + Speed)
      2. Structured "Read Full Article" sections + Key Takeaways + FAQ
      3. "Read Also" related posts section
      4. Clear editorial attribution
    """
    title = html.escape(article.get("title", "BTS Spotlight"))
    summary_bullets = article.get("summary_bullets", [])
    sections = article.get("sections", [])
    faq_items = article.get("faq", [])
    featured_image_html = ""
    preview_image_url = (source_item or {}).get("preview_image_url", "")
    if isinstance(preview_image_url, str) and preview_image_url.startswith(("https://", "http://")):
        safe_image_url = html.escape(preview_image_url, quote=True)
        image_alt = html.escape(str(article.get("title", "Related article image")), quote=True)
        attribution = ""
        if source_item and source_item.get("article_url"):
            source_url = html.escape(str(source_item["article_url"]), quote=True)
            source_name = html.escape(str(source_item.get("source", "Original Source")))
            attribution = (
                f'<figcaption style="font-size:0.85em;color:#6b7280;margin-top:6px;">'
                f'Image via <a href="{source_url}" target="_blank" '
                f'rel="nofollow noopener noreferrer">{source_name}</a></figcaption>'
            )
        featured_image_html = (
            '<figure style="margin:0 0 22px;">'
            f'<img src="{safe_image_url}" alt="{image_alt}" loading="lazy" '
            'style="display:block;width:100%;height:auto;border-radius:10px;" />'
            f'{attribution}</figure>'
        )

    # Build plain-text narration payload for the built-in browser Listen player
    listen_text = (article.get("listen_script") or "").strip()
    if not listen_text:
        listen_text = " ".join(
            p for sec in sections for p in sec.get("paragraphs", [])
        )
    word_count = _count_article_words(article)
    read_minutes = max(1, round(word_count / 200))

    audio_tag_html = ""
    if audio_url:
        safe_audio_url = html.escape(audio_url, quote=True)
        audio_tag_html = (
            f'<audio id="bts-hosted-audio" controls preload="none" '
            f'style="width:100%;margin-top:10px;" src="{safe_audio_url}"></audio>'
        )

    takeaways_html = "".join(
        f"<li>{html.escape(str(b))}</li>" for b in summary_bullets if str(b).strip()
    )

    sections_html_parts: List[str] = []
    for sec in sections:
        heading = html.escape(str(sec.get("heading", "")))
        paras = "".join(
            f"<p>{html.escape(str(p))}</p>"
            for p in sec.get("paragraphs", [])
            if str(p).strip()
        )
        sections_html_parts.append(f"<section><h2>{heading}</h2>{paras}</section>")
    sections_html = "\n".join(sections_html_parts)

    faq_html = ""
    if faq_items:
        faq_rows = "".join(
            f"<div style='margin-bottom:12px;'>"
            f"<strong>Q: {html.escape(str(q.get('question', '')))}</strong>"
            f"<p style='margin:4px 0 0;'>{html.escape(str(q.get('answer', '')))}</p>"
            f"</div>"
            for q in faq_items
            if q.get("question") and q.get("answer")
        )
        if faq_rows:
            faq_html = f"<section><h2>Frequently Asked Questions</h2>{faq_rows}</section>"

    read_also_html = ""
    if related_posts:
        links = "".join(
            f'<li><a href="{html.escape(p["url"], quote=True)}" rel="noopener">{html.escape(p["title"])}</a></li>'
            for p in related_posts
            if p.get("title") and p.get("url")
        )
        if links:
            read_also_html = (
                "<aside style='background:#f8f5ff;border-left:4px solid #6b21a8;"
                "padding:14px 18px;margin:24px 0;border-radius:6px;'>"
                "<h3 style='margin-top:0;color:#4c1d95;'>Read Also</h3>"
                f"<ul style='margin-bottom:0;'>{links}</ul>"
                "</aside>"
            )

    source_html = ""
    if source_item and source_item.get("article_url"):
        src_name = html.escape(str(source_item.get("source", "Original Source")))
        src_url = html.escape(str(source_item["article_url"]), quote=True)
        source_html = (
            f'<p style="font-size:0.9em;color:#555;">'
            f'Editorial commentary by BTS Spotlight. Reference report: '
            f'<a href="{src_url}" target="_blank" rel="nofollow noopener noreferrer">{src_name}</a>.'
            f"</p>"
        )
    else:
        source_html = (
            '<p style="font-size:0.9em;color:#555;">'
            "Original editorial commentary published by BTS Spotlight."
            "</p>"
        )

    safe_listen_json = json.dumps(listen_text).replace("</", "<\\/")

    return f"""<article class="bts-spotlight-article" style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;line-height:1.75;color:#1f2937;max-width:780px;margin:0 auto;">
  {featured_image_html}
  <div id="bts-audio-player" style="background:#faf5ff;border:1px solid #e9d5ff;border-radius:10px;padding:16px 18px;margin-bottom:22px;">
    <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;">
      <div>
        <strong style="color:#581c87;font-size:1.05em;">🎧 Listen to This Article</strong>
        <span style="display:block;font-size:0.85em;color:#6b7280;">~{read_minutes} min read &bull; Audio &amp; Text Available</span>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
        <button type="button" id="bts-listen-play" style="background:#7e22ce;color:#fff;border:none;border-radius:6px;padding:8px 14px;cursor:pointer;font-weight:600;">&#9654; Listen</button>
        <button type="button" id="bts-listen-pause" style="background:#e5e7eb;color:#111827;border:none;border-radius:6px;padding:8px 12px;cursor:pointer;">&#10074;&#10074; Pause</button>
        <button type="button" id="bts-listen-stop" style="background:#e5e7eb;color:#111827;border:none;border-radius:6px;padding:8px 12px;cursor:pointer;">&#9632; Stop</button>
        <label style="font-size:0.85em;color:#4b5563;">Speed:
          <select id="bts-listen-rate" style="padding:4px 6px;border-radius:4px;border:1px solid #d1d5db;">
            <option value="0.9">0.9x</option>
            <option value="1" selected>1.0x</option>
            <option value="1.2">1.2x</option>
          </select>
        </label>
      </div>
    </div>
    <div id="bts-listen-status" style="font-size:0.82em;color:#6b21a8;margin-top:8px;">Ready — click Listen to hear the article, or read below.</div>
    {audio_tag_html}
  </div>

  <section id="bts-readable-article">
    <div style="background:#f9fafb;border-left:4px solid #7e22ce;padding:12px 16px;margin-bottom:20px;border-radius:4px;">
      <strong style="color:#4c1d95;">Key Takeaways</strong>
      <ul style="margin:8px 0 0;padding-left:20px;">{takeaways_html}</ul>
    </div>

    {sections_html}
    {faq_html}
    {read_also_html}
  </section>

  <hr style="border:none;border-top:1px solid #e5e7eb;margin:24px 0;" />
  <footer>
    {source_html}
  </footer>

  <script>
  (function() {{
    var articleText = {safe_listen_json};
    var playBtn = document.getElementById("bts-listen-play");
    var pauseBtn = document.getElementById("bts-listen-pause");
    var stopBtn = document.getElementById("bts-listen-stop");
    var rateSel = document.getElementById("bts-listen-rate");
    var statusEl = document.getElementById("bts-listen-status");
    var hostedAudio = document.getElementById("bts-hosted-audio");
    if (!playBtn) return;

    function setStatus(msg) {{
      if (statusEl) statusEl.textContent = msg;
    }}

    playBtn.addEventListener("click", function() {{
      if (hostedAudio) {{
        hostedAudio.playbackRate = parseFloat(rateSel.value || "1");
        hostedAudio.play();
        setStatus("Playing audio narration...");
        return;
      }}
      if (!("speechSynthesis" in window)) {{
        setStatus("Audio playback is not supported in this browser; please read the article below.");
        return;
      }}
      if (window.speechSynthesis.paused) {{
        window.speechSynthesis.resume();
        setStatus("Resumed audio narration...");
        return;
      }}
      window.speechSynthesis.cancel();
      var utter = new SpeechSynthesisUtterance(articleText);
      utter.rate = parseFloat(rateSel.value || "1");
      utter.onstart = function() {{ setStatus("Listening... (use Pause or Stop anytime)"); }};
      utter.onend = function() {{ setStatus("Finished listening."); }};
      utter.onerror = function() {{ setStatus("Audio stopped."); }};
      window.speechSynthesis.speak(utter);
    }});

    pauseBtn.addEventListener("click", function() {{
      if (hostedAudio && !hostedAudio.paused) {{
        hostedAudio.pause();
        setStatus("Paused.");
        return;
      }}
      if ("speechSynthesis" in window && window.speechSynthesis.speaking) {{
        window.speechSynthesis.pause();
        setStatus("Paused.");
      }}
    }});

    stopBtn.addEventListener("click", function() {{
      if (hostedAudio) {{
        hostedAudio.pause();
        hostedAudio.currentTime = 0;
      }}
      if ("speechSynthesis" in window) {{
        window.speechSynthesis.cancel();
      }}
      setStatus("Stopped.");
    }});
  }})();
  </script>
</article>"""


# ── AdSense Required Policy Pages ──────────────────────────────────────────────

def ensure_adsense_policy_pages(
    blogger,
    blog_id: str,
    blog_name: str = "BTS Spotlight",
    blog_url: str = "",
    dry_run: bool = False,
) -> List[Dict[str, Any]]:
    """
    Create AdSense-required static pages on Blogger (Privacy Policy, About,
    Contact, Disclaimer) if they do not already exist.
    """
    safe_name = html.escape(blog_name or "BTS Spotlight")
    safe_url = html.escape(blog_url or "this website")

    required_pages = [
        {
            "title": "Privacy Policy",
            "content": (
                f"<p>Welcome to <strong>{safe_name}</strong> ({safe_url}). Your privacy is important to us.</p>"
                "<h2>Information We Collect</h2>"
                "<p>We do not require account registration to read or listen to articles. Standard server logs and "
                "Blogger analytics may collect non-personally identifiable information such as browser type, "
                "referring pages, and visit timestamps.</p>"
                "<h2>Google AdSense &amp; Advertising Cookies</h2>"
                "<p>Third-party vendors, including Google, use cookies to serve ads based on a visitor's prior visits "
                "to this website or other websites. Google's use of advertising cookies enables it and its partners "
                "to serve ads to visitors based on their visit to this site and/or other sites on the Internet.</p>"
                "<p>Visitors may opt out of personalized advertising by visiting "
                '<a href="https://www.google.com/settings/ads" target="_blank" rel="noopener">Google Ads Settings</a> '
                'or <a href="https://www.aboutads.info/choices/" target="_blank" rel="noopener">aboutads.info</a>.</p>'
                "<h2>External Links</h2>"
                "<p>Our articles cite official news outlets and public sources. We are not responsible for the "
                "privacy practices of external websites.</p>"
            ),
        },
        {
            "title": "About",
            "content": (
                f"<p><strong>{safe_name}</strong> is an independent music commentary and culture blog dedicated to "
                "covering BTS, member solo projects, chart milestones, and global pop culture.</p>"
                "<p>Every article offers both an interactive audio listening option and a full written breakdown "
                "so readers can enjoy content in the format they prefer.</p>"
            ),
        },
        {
            "title": "Contact",
            "content": (
                f"<p>Have a question, correction, or feedback for <strong>{safe_name}</strong>?</p>"
                "<p>You can reach our editorial team by leaving a comment on any article or contacting us "
                "through our official YouTube channel linked in the blog navigation.</p>"
            ),
        },
        {
            "title": "Disclaimer",
            "content": (
                f"<p><strong>{safe_name}</strong> is an independent fan commentary publication and is not affiliated "
                "with, endorsed by, or officially connected to BIGHIT MUSIC, HYBE, or BTS.</p>"
                "<p>All trademarks, artist names, and referenced media belong to their respective owners. "
                "Articles represent independent editorial commentary and cite public sources where applicable.</p>"
            ),
        },
    ]

    existing_titles = set()
    if not dry_run and blogger is not None:
        try:
            resp = blogger.pages().list(blogId=blog_id).execute()
            existing_titles = {
                p.get("title", "").strip().lower() for p in resp.get("items", [])
            }
        except HttpError as e:
            logger.error(f"Failed to list existing Blogger pages: {e}")
            return []

    results: List[Dict[str, Any]] = []
    for page in required_pages:
        if page["title"].lower() in existing_titles:
            logger.info(f"⏭️  Policy page already exists: {page['title']}")
            results.append({"title": page["title"], "status": "exists"})
            continue

        if dry_run or blogger is None:
            logger.info(f"[DRY RUN] Would create policy page: {page['title']}")
            results.append({"title": page["title"], "status": "dry_run"})
            continue

        try:
            created = blogger.pages().insert(
                blogId=blog_id,
                body={"title": page["title"], "content": page["content"]},
            ).execute()
            logger.info(f"✅ Created AdSense policy page: {page['title']} -> {created.get('url', '')}")
            results.append({
                "title": page["title"],
                "status": "created",
                "url": created.get("url", ""),
            })
        except HttpError as e:
            logger.error(f"❌ Failed to create page '{page['title']}': {e}")
            results.append({"title": page["title"], "status": "error", "error": str(e)})

    return results


# ── History Tracking ───────────────────────────────────────────────────────────

def _record_blogger_history(
    history_path: Path,
    article: Dict[str, Any],
    post_url: str,
    post_id: str,
    is_draft: bool,
) -> None:
    history: Dict[str, Any] = {"posts": []}
    if history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            history = {"posts": []}

    history.setdefault("posts", []).append({
        "title": article.get("title", ""),
        "post_id": post_id,
        "url": post_url,
        "is_draft": is_draft,
        "published_at": datetime.now(timezone.utc).isoformat(),
    })
    history["posts"] = history["posts"][-200:]
    history_path.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")


# ── CLI ────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Generate and publish AdSense-compliant BTS articles to Google Blogger."
    )
    parser.add_argument("--topic", default=None, help="Custom article topic (optional)")
    parser.add_argument("--draft", action="store_true", help="Publish as a Blogger draft instead of live")
    parser.add_argument("--setup-pages", action="store_true",
                        help="Create AdSense-required Privacy Policy, About, Contact, Disclaimer pages")
    parser.add_argument("--dry-run", action="store_true",
                        help="Generate article and HTML preview without posting to Blogger")
    parser.add_argument("--output", default="output/blogger", help="Output directory")
    args = parser.parse_args()

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)
    history_path = output_dir / "blogger_history.json"

    blog_id = os.environ.get("BLOGGER_BLOG_ID", "").strip()
    blogger = _get_blogger_service() if not args.dry_run else None

    if not args.dry_run:
        if not blog_id:
            logger.error("BLOGGER_BLOG_ID environment variable is not set.")
            sys.exit(1)
        if blogger is None:
            logger.error("Blogger OAuth credentials are missing or invalid.")
            sys.exit(1)

    blog_info = _get_blog_info(blogger, blog_id) if blogger else {"id": blog_id, "name": "BTS Spotlight", "url": ""}

    if args.setup_pages:
        page_results = ensure_adsense_policy_pages(
            blogger=blogger,
            blog_id=blog_id,
            blog_name=blog_info["name"],
            blog_url=blog_info["url"],
            dry_run=args.dry_run,
        )
        (output_dir / "policy_pages_result.json").write_text(
            json.dumps(page_results, indent=2), encoding="utf-8"
        )
        if not args.topic:
            logger.info("Policy pages setup finished.")
            return

    # 1. Pick topic / source story
    source_item: Optional[Dict[str, Any]] = None
    effective_topic = (args.topic or "").strip()
    if not effective_topic:
        if args.dry_run:
            effective_topic = _DRY_RUN_ARTICLE["title"]
        else:
            candidates = fetch_bts_articles(output_dir, max_age_days=30)
            if not candidates:
                logger.error("No unused BTS RSS story found in the last 30 days.")
                sys.exit(1)
            source_item = candidates[0]
            effective_topic = source_item["title"]
            logger.info(f"Selected topic from RSS: {effective_topic}")

    # 2. Generate long-form original article
    article = generate_blogger_article(
        topic=effective_topic,
        source_item=source_item,
        dry_run=args.dry_run,
    )

    # 3. Validate AdSense policy compliance
    compliance = validate_adsense_compliance(article, history_path=history_path)
    logger.info(
        f"AdSense check: compliant={compliance['compliant']} | words={compliance['word_count']}"
    )
    if not compliance["compliant"]:
        for issue in compliance["issues"]:
            logger.error(f"AdSense policy issue: {issue}")
        sys.exit(1)

    # 4. Optional MP3 synthesis (artifact + optional hosted audio URL)
    audio_path = output_dir / "article_audio.mp3"
    synthesize_article_audio(article.get("listen_script", ""), audio_path)
    audio_base_url = os.environ.get("BLOGGER_AUDIO_BASE_URL", "").strip()
    audio_url = f"{audio_base_url.rstrip('/')}/{audio_path.name}" if audio_base_url else ""

    # 5. Build interactive Listen + Read + Read Also HTML
    related_posts = _fetch_related_posts(blogger, blog_id, max_results=3)
    post_html = build_blogger_post_html(
        article=article,
        source_item=source_item,
        related_posts=related_posts,
        audio_url=audio_url,
    )

    preview_path = output_dir / "post_preview.html"
    preview_path.write_text(post_html, encoding="utf-8")
    logger.info(f"📄 Saved HTML preview -> {preview_path}")

    if args.dry_run:
        result = {
            "status": "dry_run",
            "title": article["title"],
            "word_count": compliance["word_count"],
            "labels": article.get("labels", []),
            "preview_html": str(preview_path),
        }
        (output_dir / "post_result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        logger.info("✅ Dry run complete.")
        return

    # 6. Publish to Blogger
    body = {
        "kind": "blogger#post",
        "blog": {"id": blog_id},
        "title": article["title"],
        "content": post_html,
        "labels": article.get("labels", ["BTS", "K-Pop"])[:10],
    }

    try:
        created = blogger.posts().insert(
            blogId=blog_id,
            body=body,
            isDraft=args.draft,
        ).execute()
        post_id = created.get("id", "")
        post_url = created.get("url", "")
        logger.info(
            f"✅ Published to Blogger ({'DRAFT' if args.draft else 'LIVE'}): "
            f"{article['title']} -> {post_url}"
        )

        if source_item:
            record_bts_article_used(output_dir, source_item)
        _record_blogger_history(history_path, article, post_url, post_id, args.draft)

        result = {
            "status": "draft" if args.draft else "published",
            "post_id": post_id,
            "url": post_url,
            "title": article["title"],
            "word_count": compliance["word_count"],
            "labels": body["labels"],
        }
        (output_dir / "post_result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    except HttpError as e:
        logger.error(f"❌ Failed to publish post to Blogger: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()

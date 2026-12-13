# 💜 BTS Spotlight — Viral YouTube Shorts Automation Pipeline

> **A BTS-focused YouTube Shorts pipeline built to run on GitHub Actions using free-tier services.** Free quotas, API eligibility, and service terms can change; this project cannot guarantee $0 operation forever or guarantee viral reach.

Inspired by **[MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo.git)** (viral psychological hooks and sentence-by-sentence visual alignment) and **[Remotion](https://github.com/remotion-dev/remotion.git)** (dynamic word-by-word karaoke captions, animated subscribe conversion overlays, video progress bars).

---

## 🔒 100% Strict BTS-Only Content Guardrail

This pipeline is strictly locked to **BTS only**:
- **Topic Scope:** Only BTS (Bangtan Sonyeondan) group achievements, Guinness World Records, Billboard milestones, album eras (*Love Yourself, Map of the Soul, BE, Proof*), and member updates for **RM (Kim Namjoon), Jin (Kim Seokjin), SUGA (Min Yoongi / Agust D), J-Hope (Jung Hoseok), Jimin (Park Jimin), V (Kim Taehyung), and Jungkook (Jeon Jungkook)**.
- **Source and relevance checks:** Scheduled BTS scripts require a recent RSS story, a valid Groq response, and a BTS relevance check. If a source or script is unavailable, the run fails instead of recycling an old claim.

---

## 💡 $0 Cost Architecture (Zero External Infrastructure)

- ❌ **No S3 buckets:** Videos are generated locally in temporary disk (`output/`) and streamed directly to YouTube via YouTube Data API v3.
- ❌ **No database:** No PostgreSQL, MySQL, Redis, or Prisma required.
- ❌ **No Telegram bot:** Clean, standard GitHub Actions run logs and artifact tracking.
- **No project database or Docker required** for this Python scheduled workflow.
- Uses GitHub-hosted Actions runners, Groq API, Gemini free tier fallback, free Neural Edge TTS (`edge-tts` + `gTTS` fallback), FFmpeg, Pillow, and YouTube Data/Analytics APIs. These have free tiers or no direct charge, subject to current quotas, eligibility, and terms.

---

## 🌟 Key Features

- 🎯 **Viral BTS Hook Script Engine**: 3-second pattern interrupts, record-breaking facts, and emotional ARMY moments.
- 🎬 **Multi-Clip Visuals & Aesthetic Cards**: Generates high-res purple-and-gold BTS visual cards or downloads concert/stage clips matching every sentence.
- 🎨 **Motion Graphics Compositor**:
  - **Dynamic Karaoke Subtitles**: Word-by-word active highlighting with drop shadows.
  - **Animated SUBSCRIBE Conversion Badge**: Pop-up banner driving casual viewers to subscribe.
  - **Top Progress Bar Overlay**: Visual indicator keeping viewers watching until the end.
- **Narration-only audio**: The finished video contains generated speech without background music.
- **Source-linked metadata:** Generates a concise title, a few relevant hashtags, a source link, and a story-specific viewer question in the description.
- 💬 **Automated Comment Replies**: Automatically engages with fans and answers comments in a warm ARMY persona.
- **Article-matched opening visual**: Uses the image advertised by the selected article Open Graph/Twitter metadata when available; generated editorial cards are the fallback.

---

## 📡 Pipeline Architecture

```
1. src/generate_script.py          -> Groq BTS script + learned strategy guidance
2. src/fetch_content.py            -> Article preview image + original editorial cards for BTS stories
3. src/generate_audio.py           -> Free Neural Edge TTS + exact word timestamps + loudness norm
4. src/build_video.py              -> FFmpeg video compositor (motion zoom, hook banner, captions, progress bar)
5. src/generate_metadata.py        -> Source-linked title, hashtags, and viewer question
6. src/agents/pre_publish_agent.py -> Agent 1: Audits & auto-repairs scripts, titles, voices, video & thumbnail
7. src/upload_video.py             -> Direct YouTube Data API v3 upload + custom thumbnail
8. src/agents/performance_agent.py -> Agent 2: Monitors metrics, optimizes live metadata, replies & learns strategy
```

---

## 🔑 Credentials in GitHub Secrets

Add these to your **GitHub Repository Secrets** (Settings → Secrets and variables → Actions):

| Secret Name | Required? | Used for |
| :--- | :--- | :--- |
| `GROQ_API_KEY` | **Required** | Source-bound scripts and comment replies. Groq free-tier rate limits apply. |
| `YOUTUBE_CREDENTIALS_JSON` | **Required** | Base64-encoded YouTube OAuth2 credentials for publishing. |

### Blogger OAuth credentials

The Google Cloud `client_secret_*.json` download is only the OAuth client configuration; it does not contain the refresh token required by the Blogger workflow. With the Blogger account authorized to edit the target blog, run this locally using that downloaded file:

```bash
python src/setup_oauth.py --client-secrets "client_secret_729393071984-2533jk9maicgsmckiblfq98j1jru554h.apps.googleusercontent.com.json" --blogger-only
```

Complete the Google consent screen, then copy the printed base64 value into the GitHub Actions repository secret `BLOGGER_CREDENTIALS_JSON`. Keep the downloaded client file and generated credentials private; do not commit them. Ensure `BLOGGER_BLOG_ID` is set to the numeric ID of the blog the authorized account can edit. The workflow defaults it to the project’s configured blog ID when the secret is absent.

### Switching to a different YouTube channel

The YouTube channel is selected during Google OAuth authorization. The project
cannot change it from Google Cloud Console or by changing a channel name in this
repository. Generate credentials while signed into the Google account that
manages the new channel, then replace the existing `YOUTUBE_CREDENTIALS_JSON`
GitHub Actions secret.

1. In [Google Cloud Console](https://console.cloud.google.com/), select or create
   the project for this integration. Under **APIs & Services → Library**, enable
   **YouTube Data API v3**.
2. Under **APIs & Services → OAuth consent screen**, configure the audience and
   add the Google account that manages the channel as a test user if the app is
   in Testing.
3. Under **APIs & Services → Credentials**, create or use an OAuth client of
   type **Desktop app**, then download its client JSON. The new channel must
   already be accessible to the Google account you will authorize.
4. In YouTube Studio, find the channel ID under **Settings → Channel → Advanced
   settings**.
5. From the repository root, run the following locally (not in GitHub Actions):

   ```powershell
   python src/setup_oauth.py --client-secrets "C:\path\to\client_secret.json" --expected-channel-id "UC..."
   ```

   Sign in with the intended Google account and select the new channel if
   Google presents a channel/account choice. The script checks that the
   expected channel ID is visible to the authorization and will not print
   replacement credentials if it is not. The generated value is sensitive; do
   not paste it into chat or commit it.
6. In GitHub, open **Settings → Secrets and variables → Actions**, edit
   `YOUTUBE_CREDENTIALS_JSON`, and replace its value with the generated
   base64-encoded value.

Daily uploads, comment replies, and performance reporting all use this secret.
The OAuth app's consent-screen status and any Google verification or YouTube
API upload restrictions are controlled by Google and must be completed in
Cloud Console if prompted.

---

## 🚀 Running & Automation

### Automated Daily Uploads (GitHub Actions)
The workflow in `.github/workflows/daily_upload.yml` runs daily on schedule (12:30 UTC) or can be triggered manually:
1. Go to your repository on GitHub.
2. Click **Actions → 💜 BTS Spotlight — Daily Shorts Upload → Run workflow**.
3. Click **Run workflow**. Scheduled and manual runs publish BTS-only content when a recent source item and valid script are available.

For the editorial changes and Studio metrics to review, see [the BTS Shorts growth playbook](docs/BTS_GROWTH_PLAYBOOK.md).

### Local Testing (Dry Run)
Test the entire pipeline locally without calling external APIs or uploading to YouTube:
```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Test dry-run
python main.py --dry-run
```

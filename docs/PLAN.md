# Shorts Autopilot — Build Plan

> **For Claude Code:** This file is the full spec. Build it **phase by phase, in order**. Finish each phase's acceptance checks before you start the next one. Stop and ask me if a step needs a secret, an account action or a judgment call. Don't guess those. Keep everything free: no paid APIs, no paid hosting.

---

## 0. What we're building

A Python pipeline that:

1. Picks a topic (from my own idea inbox first, otherwise generated)
2. Writes a 30–60 s script in my channel's voice and format
3. Makes a voiceover (AI voice **or** my own recording)
4. Gathers matching vertical b-roll
5. Puts together a 1080×1920 Short with animated captions, a hook title card and background music
6. Sends it to me on **Telegram** with **Approve / Regenerate / Reject** buttons
7. When I approve, uploads it to YouTube with title, description, tags and an AI-disclosure flag, at a scheduled time
8. Pulls performance stats weekly and uses them to choose future topics

It runs on a schedule on **GitHub Actions** (free) and costs ₹0.

### Hard rules (these protect monetization, so don't break them)

- **Never auto-publish without my approval.** Human review is part of the design. YouTube demonetizes channels for "inauthentic / mass-produced / template-based" content.
- **Variety by design.** Rotate between several formats and visual styles. Never reuse the same script structure twice in a row. Reject topics too similar to past ones.
- **My angle in every video.** Every script must include at least one "take" line drawn from `config/channel.yaml → persona.opinions` or from my own idea note.
- **No copyrighted media.** Use only Pexels/Pixabay footage, music from the `assets/music/` folder I fill myself (YouTube Audio Library), and OFL-licensed fonts.
- **Disclose AI content.** Set `containsSyntheticMedia` whenever AI voice or AI visuals are used.
- **No fake experts.** No AI persona that presents itself as a doctor, lawyer or financial advisor, and no medical, legal or individual financial advice.

---

## 1. Tech stack (all free)

| Job | Tool | Notes |
|---|---|---|
| Language | Python 3.11+ | Use `uv` or `pip` + `requirements.txt` |
| Script LLM | Google Gemini API free tier (primary), Groq free tier (fallback) | Pluggable provider interface. Model names go in config, not code |
| Voice (AI) | **Kokoro-82M** (Apache-2.0, runs on CPU) | Optional fallback: Piper. Don't use Edge-TTS by default (unofficial use of a Microsoft service) |
| Voice (mine) | Upload a voice note to the Telegram bot | Pipeline cleans it with FFmpeg (`loudnorm`, `afftdn`, silence trim) |
| Captions / timings | `faster-whisper` (model `base.en` or `small.en`, int8 on CPU) | Word-level timestamps |
| Stock footage | Pexels Video API (primary), Pixabay API (fallback) | Free keys. Prefer portrait clips. Cache downloads |
| Video assembly | FFmpeg (subprocess) + Pillow for text cards | Don't use MoviePy for the final render (slow). Pillow/ASS subtitles are fine |
| Captions style | ASS subtitle file burned in with FFmpeg `subtitles=` filter | Word-by-word highlight (karaoke style) |
| Review | Telegram Bot API (`python-telegram-bot` or plain `requests`) | Inline keyboard buttons |
| Upload | YouTube Data API v3 (`google-api-python-client`, OAuth 2.0) | Scope: `youtube.upload` (+ `youtube.readonly`, `yt-analytics.readonly` for stats) |
| Scheduling | GitHub Actions cron | Public repo = unlimited minutes; private = 2,000 min/month |
| State | `state/` folder (JSON files) committed by the workflow to a `state` branch | Video files go in Actions artifacts, never in git |
| Config | YAML (`pydantic` models for validation) | |
| Tests | `pytest` | Mock all network calls |

---

## 2. Repo layout

```
shorts-autopilot/
├── CLAUDE.md                  # short summary of this plan + hard rules
├── PLAN.md                    # this file
├── README.md                  # setup guide for me (written in Phase 9)
├── requirements.txt
├── .env.example               # every env var, with no real values
├── .gitignore                 # .env, token*.json, client_secret*.json, output/, cache/
├── config/
│   ├── channel.yaml           # niche, persona, formats, posting times (I fill this)
│   └── settings.yaml          # technical settings (resolution, CRF, models, limits)
├── assets/
│   ├── fonts/                 # Montserrat-ExtraBold.ttf, Inter-Bold.ttf (OFL)
│   ├── music/                 # I drop YouTube Audio Library tracks here
│   └── brand/                 # optional logo/watermark png
├── prompts/
│   ├── topic.md
│   ├── script.md
│   ├── metadata.md
│   └── broll_queries.md
├── src/autopilot/
│   ├── __init__.py
│   ├── cli.py                 # entry point: `python -m autopilot <command>`
│   ├── config.py              # load + validate YAML and env
│   ├── models.py              # pydantic: Topic, Script, Scene, VideoJob, JobStatus
│   ├── state.py               # read/write state JSON, atomic writes
│   ├── llm/
│   │   ├── base.py            # LLMProvider protocol: generate_json(prompt, schema)
│   │   ├── gemini.py
│   │   └── groq.py
│   ├── topics.py              # idea inbox → generated topics → dedupe → pick
│   ├── scriptwriter.py        # script + scenes + on-screen hook
│   ├── voice/
│   │   ├── base.py
│   │   ├── kokoro_tts.py
│   │   └── own_voice.py       # cleans my uploaded recording
│   ├── transcribe.py          # faster-whisper → word timestamps
│   ├── broll.py               # Pexels/Pixabay search, download, cache, crop to 9:16
│   ├── captions.py            # builds .ass file with word highlights
│   ├── render.py              # FFmpeg graph: clips + captions + hook card + music + ducking
│   ├── metadata.py            # title, description, tags, hashtags
│   ├── review_bot.py          # Telegram: send preview, read button presses, idea inbox
│   ├── uploader.py            # YouTube resumable upload + scheduling
│   ├── analytics.py           # weekly stats pull → state/performance.json
│   └── utils/ (logging.py, retry.py, ffmpeg.py, similarity.py)
├── scripts/
│   └── get_youtube_token.py   # one-time local OAuth to get a refresh token
├── state/                     # (lives on the `state` branch in CI)
│   ├── jobs.json
│   ├── used_topics.json
│   ├── ideas.json
│   └── performance.json
├── tests/
└── .github/workflows/
    ├── produce.yml            # makes new videos → sends to Telegram
    ├── review.yml             # polls Telegram for approvals → uploads
    └── analytics.yml          # weekly stats
```

---

## 3. Config files

### `config/channel.yaml` (I fill this in; ship it with clearly marked placeholders)

```yaml
channel:
  name: "<CHANNEL NAME>"
  niche: "<e.g. Python tips for beginners>"
  audience: "<who watches, e.g. Indian college students learning to code>"
  language: "en"
  category_id: 27            # 27 Education, 28 Science & Tech, 22 People & Blogs

persona:
  voice_mode: "ai"           # "ai" or "own"
  kokoro_voice: "am_michael" # any Kokoro voice id
  tone: "<e.g. blunt, funny, fast-paced>"
  opinions:                  # my real takes. At least one goes into each script
    - "<opinion 1>"
    - "<opinion 2>"
  banned_topics: ["medical advice", "stock picks", "politics"]

formats:                     # rotated. Never the same format twice in a row
  - id: myth_vs_fact
    description: "State a common myth, then bust it with one concrete example."
  - id: three_things
    description: "Three quick, surprising points, numbered on screen."
  - id: mistake_fix
    description: "Show a common mistake, then the fix, with a before/after."
  - id: question_hook
    description: "Open with a question viewers get wrong, reveal the answer at the end."

visual_styles:               # rotated too
  - { id: bold_yellow, caption_color: "#FFE600", highlight_color: "#FFFFFF", font: "Montserrat-ExtraBold" }
  - { id: clean_white, caption_color: "#FFFFFF", highlight_color: "#00E5FF", font: "Inter-Bold" }

schedule:
  timezone: "Asia/Kolkata"
  publish_slots: ["12:30", "19:00"]   # local times
  max_videos_per_day: 2
  produce_ahead: 3                    # keep this many approved videos queued
```

### `config/settings.yaml`

```yaml
video: { width: 1080, height: 1920, fps: 30, crf: 21, preset: "veryfast", max_seconds: 60, min_seconds: 25 }
audio: { music_volume_db: -20, duck_under_voice: true, loudnorm_target: -14 }
llm:
  primary: { provider: gemini, model: "<current free Gemini flash model>" }
  fallback: { provider: groq, model: "<current free Groq Llama model>" }
whisper: { model: "base.en", compute_type: "int8" }
broll: { provider_order: ["pexels", "pixabay"], min_clip_seconds: 3, prefer_portrait: true }
dedupe: { similarity_threshold: 0.82 }
youtube: { privacy_on_upload: "private", use_publish_at: true, made_for_kids: false }
```

### `.env.example`

```
GEMINI_API_KEY=
GROQ_API_KEY=
PEXELS_API_KEY=
PIXABAY_API_KEY=
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
YOUTUBE_CLIENT_ID=
YOUTUBE_CLIENT_SECRET=
YOUTUBE_REFRESH_TOKEN=
```

---

## 4. Data model (`models.py`)

```
JobStatus: IDEA → SCRIPTED → VOICED → RENDERED → IN_REVIEW → APPROVED → UPLOADED → PUBLISHED
           (plus REJECTED, FAILED with error message, REGENERATE)

VideoJob:
  id (short uuid), created_at, status, format_id, style_id
  topic: { title, angle, source: "inbox" | "generated" | "analytics", source_idea_id? }
  script: { hook (≤ 8 words, shown on screen), lines: [Scene], cta, full_text, word_count }
  Scene: { text, broll_query, duration_hint }
  voice_path, words: [{word, start, end}], video_path, artifact_name, thumbnail_frame_s
  metadata: { title (≤ 70 chars), description, tags[], hashtags[] }
  youtube: { video_id?, publish_at?, uploaded_at? }
  telegram_message_id?, attempts, error?
```

Every status change is saved to `state/jobs.json` straight away, so a crashed run can resume.

---

## 5. Build phases

### Phase 1 — Skeleton, config, state, CLI
- Set up the repo, `requirements.txt`, `.gitignore`, `.env.example`, `CLAUDE.md`
- `config.py` loads YAML and validates it with pydantic. Clear error messages for missing fields and placeholder values (`<...>`)
- `state.py` does atomic JSON read/write (write temp file, then rename)
- CLI commands (implement them as stubs now): `check`, `produce`, `review`, `upload-due`, `analytics`, `run-job <id>`, `render-only <id>`
- `python -m autopilot check` tests each API key with a cheap call and prints a ✅/❌ table

**Acceptance:** `pytest` passes; `check` runs and reports what's missing without crashing.

### Phase 2 — LLM layer + topics + script
- `LLMProvider.generate_json(prompt, json_schema)`: ask for JSON only, validate with pydantic, retry up to 3 times on bad JSON. If the primary fails, use the fallback provider
- **Topics (`topics.py`)**, in priority order:
  1. Unused ideas from `state/ideas.json` (my Telegram idea inbox)
  2. Topics similar to my best performers (from `performance.json`, once it exists)
  3. Freshly generated: ask the LLM for 15 candidates in the niche
- **Dedupe:** compare each candidate with every used topic. Use TF-IDF cosine (`scikit-learn`), or simple token Jaccard if you want to avoid the dependency. Drop anything above the threshold. Also drop banned topics
- **Script (`scriptwriter.py`)**, using `prompts/script.md`, which must enforce:
  - Hook in the first 2 seconds (≤ 12 spoken words), plus an on-screen hook of ≤ 8 words
  - 90–150 words total (≈ 35–55 s)
  - The chosen format's structure
  - At least one line built from `persona.opinions` or from the source idea
  - 4–8 scenes, each with a concrete, visual b-roll search query (2–4 words, e.g. "typing laptop night")
  - A short CTA that isn't "like and subscribe" every time (rotate a few)
  - No claims a reader can't check; don't invent statistics
- Choose the format and style to avoid repeating the previous job's

**Acceptance:** `python -m autopilot produce --dry-run --stop-after script` prints a valid script JSON for 3 different topics, each with a different format.

### Phase 3 — Voice
- `kokoro_tts.py`: text → 24 kHz WAV. Strip characters it can't say. Put a short pause between scenes
- `own_voice.py`: take my Telegram voice note (.ogg), convert to WAV, denoise (`afftdn`), trim silence at the ends, normalize loudness
- Both return the WAV path and its duration. If the duration is outside min/max seconds, ask the LLM to shorten or lengthen the script and try again (max 2 tries)

**Acceptance:** a WAV of 25–60 s exists for a test script, and it sounds clean.

### Phase 4 — Word timings + captions
- `transcribe.py`: faster-whisper with `word_timestamps=True` on the voice WAV
- Align the Whisper words with the script text, so captions show the script's spelling, not Whisper's guesses (use `difflib` sequence matching)
- `captions.py`: build an `.ass` file
  - 2–4 words per caption chunk; the active word gets the highlight color and a slight scale-up
  - Centered at about 60% of the screen height, thick outline, no box
  - Style comes from the job's visual style

**Acceptance:** the `.ass` file opens in a player alongside the WAV, and the words land in sync (within ~100 ms).

### Phase 5 — B-roll
- `broll.py`: for each scene, search Pexels (portrait first), then Pixabay. Choose clips whose length ≥ the scene's duration. Prefer HD, not 4K (smaller downloads)
- Cache downloads in `cache/broll/<provider>_<id>.mp4`. Never use the same clip twice in one video. Avoid clips used in the last 10 videos (track them in state)
- Normalize each clip with FFmpeg: scale and crop to 1080×1920, 30 fps, no audio, trimmed to the scene length
- If a scene gets no results, retry with a simpler query from the LLM, then fall back to an animated gradient background with large text

**Acceptance:** each scene of a test script has a 9:16 clip of the right length.

### Phase 6 — Render
- `render.py` builds one FFmpeg command (or two passes if needed):
  1. Concatenate the scene clips, with a quick crossfade (0.15 s) or hard cuts
  2. Hook card: the first ~1.5 s shows the on-screen hook in big text (Pillow-rendered PNG overlay, slight zoom-in)
  3. Burn in the captions from the `.ass` file
  4. Audio: voice + a random track from `assets/music/`, music at −20 dB, `sidechaincompress` ducking under the voice, `loudnorm` to −14 LUFS
  5. Optional small watermark/logo
  6. Output: H.264, CRF from settings, `-preset veryfast`, AAC 192k, `+faststart`
- Keep the total length at or under `max_seconds`
- Pick a thumbnail frame time (the frame with the hook card)

**Acceptance:** `render-only <id>` makes an MP4 that plays on a phone, looks sharp, with synced captions and music that drops under the voice.

### Phase 7 — Metadata + Telegram review
- `metadata.py`: the LLM writes a title (≤ 70 chars, no clickbait lies), a 2–4 line description (with a short "AI voice used" note when relevant), 8–15 tags and 3 hashtags including `#shorts`
- `review_bot.py`:
  - **Send for review:** the video (Telegram bots can upload up to 50 MB; re-encode at a higher CRF if the file is bigger), plus a caption with the title, the script and the planned publish slot, plus buttons: ✅ Approve · 🔁 Regenerate · ✏️ Edit title · ❌ Reject
  - **Poll for button presses** with `getUpdates` and a stored offset (no webhook, no server needed). Only accept updates from `TELEGRAM_CHAT_ID`
  - **Edit title:** the bot asks me for a new title, and my next text message replaces it
  - **Regenerate:** marks the job REGENERATE; the next produce run redoes it with a different format
  - **Idea inbox:** any message from me that starts with `idea:` goes into `state/ideas.json`. Any voice note I send while `voice_mode: own` is attached to the oldest job waiting for a voice
  - Commands: `/status` (queue summary), `/pause`, `/resume`, `/next` (produce one now)

**Acceptance:** I receive a test video on Telegram, press Approve, and the job's status becomes APPROVED after the next `review` run.

### Phase 8 — YouTube upload
- `scripts/get_youtube_token.py`: run once on my laptop. It opens the Google consent screen and prints the refresh token for me to save as a GitHub secret
- `uploader.py`:
  - Resumable upload (`MediaFileUpload(..., resumable=True)`) with retries and exponential backoff
  - `snippet`: title, description, tags, categoryId
  - `status`: `privacyStatus: "private"` + `publishAt` (the next free publish slot, converted to UTC ISO-8601), `selfDeclaredMadeForKids: false`, `containsSyntheticMedia: true` when AI voice or visuals were used
  - Save the returned video ID, then send me a Telegram message with the link
  - Handle `quotaExceeded`: stop for the day, keep the job APPROVED, try again in the next run
- `upload-due`: upload approved jobs into the next open slots, at most `max_videos_per_day`

**Important setup notes for me (put these in the README):**
1. In Google Cloud Console: create a project, enable **YouTube Data API v3** and **YouTube Analytics API**, and create an **OAuth client of type Desktop app**.
2. On the OAuth consent screen, add my Google account as a test user, **then set the publishing status to "In production"**. In "Testing" mode, refresh tokens expire after 7 days and the pipeline breaks every week. Seeing an "unverified app" warning is fine because I'm the only user.
3. **Videos uploaded by an unaudited API project are locked to private.** To publish publicly through the API, submit the YouTube API Services audit form (free; it can take a few weeks). **Until it passes**, set `UPLOAD_MODE=manual`: on approval, the bot sends me the final file plus ready-to-copy title/description/tags, and I upload from the YouTube app in about a minute. Implement both modes.
4. The daily quota is 10,000 units by default, and an upload costs about 1,600 units (check the current quota table). That's about 6 uploads a day, which is enough.

**Acceptance:** with `UPLOAD_MODE=api`, a test video uploads as private with a scheduled time. With `UPLOAD_MODE=manual`, the bot sends the file plus metadata.

### Phase 9 — Automation (GitHub Actions)
- **`produce.yml`**: runs twice a day (cron in UTC; 06:30 and 14:30 IST = `0 1 * * *` and `0 9 * * *`) and on `workflow_dispatch`
  - Set up Python, `apt-get install ffmpeg`, cache pip + Kokoro/Whisper model files + `cache/broll` (with `actions/cache`)
  - Check out the `state` branch into `state/`
  - Run `produce` until `produce_ahead` approved-or-in-review jobs exist (max 2 per run)
  - Upload each rendered MP4 as an Actions artifact (retention 14 days) and record the artifact name in the job
  - Commit `state/` back to the `state` branch (`git pull --rebase` first; retry on conflict)
- **`review.yml`**: every 15 min (`*/15 * * * *`; GitHub may run it late, which is fine)
  - Poll Telegram, update job statuses, then run `upload-due` (download the artifact for each approved job with the GitHub API, then upload it)
  - Commit state
- **`analytics.yml`**: weekly
- All workflows share one `concurrency` group so they never write state at the same time
- Secrets come from GitHub repository secrets only. Never print them in logs

**Acceptance:** a manual `workflow_dispatch` of `produce` → video on my Telegram → Approve → within ~15–30 min it's uploaded (or sent to me in manual mode).

### Phase 10 — Analytics feedback loop
- `analytics.py`: for videos uploaded in the last 28 days, pull views, average view percentage, likes and subscribers gained (YouTube Analytics API, `yt-analytics.readonly`)
- Score each video (e.g. `views × avg_view_pct`), and store per-format and per-topic-cluster averages in `performance.json`
- `topics.py` uses this: 40% of generated topics should be close to the top 3 performers, the rest new
- Weekly Telegram summary: top 3 and bottom 3 videos, best format, and one suggestion

**Acceptance:** after a few uploads, `analytics` writes `performance.json` and sends me the summary.

---

## 6. Reliability rules (apply everywhere)

- Each step can be repeated safely: re-running a job resumes from its last completed status and skips work that's already done
- All network calls use a retry helper with backoff; log every failure with the job ID
- A job that fails 3 times → FAILED, and the bot tells me the error in one line
- `--dry-run` flag on every command: does everything except send Telegram messages and upload
- Structured logging (`logging` + JSON lines), no `print` in library code
- Temp files go in `output/<job_id>/` and are deleted after a successful upload

## 7. Tests (pytest)

- Config validation (placeholders rejected, bad YAML reported clearly)
- State: atomic writes, status changes, resuming
- Dedupe: near-duplicate topics rejected
- Script validator: word count, hook length, scene count, opinion line present
- Caption chunking and timing math
- FFmpeg command builder (check the command strings; no real rendering in unit tests)
- Telegram update parsing (approve, regenerate, edit-title, idea, foreign chat ignored)
- Uploader: slot calculation in Asia/Kolkata → UTC, quota error handling (mock the API)
- One slow end-to-end test (`-m e2e`, skipped by default) that renders a real 10 s video from fixtures

## 8. What I (the human) need to do

1. Fill in `config/channel.yaml` with my niche, audience, tone and **real opinions**
2. Put 10–20 tracks from the YouTube Audio Library into `assets/music/`
3. Create free keys: Gemini, Groq, Pexels, Pixabay
4. Create a Telegram bot with @BotFather and get my chat ID
5. Do the Google Cloud setup (Phase 8 notes) and run `get_youtube_token.py` once
6. Add every secret to GitHub → Settings → Secrets → Actions
7. Submit the YouTube API audit form, and use `UPLOAD_MODE=manual` until it's approved
8. **Review every video before it goes out**, and send the bot `idea:` messages regularly. That's my 5 minutes a day, and it's what keeps the channel monetizable.

## 9. Definition of done

- `python -m autopilot check` is all ✅
- Two produce runs a day bring fresh, varied Shorts to my Telegram without me doing anything
- One tap approves a Short, and it publishes at the next slot
- The weekly summary arrives on Sunday
- The README lets me set everything up again from scratch in under an hour

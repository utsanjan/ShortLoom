# ShortLoom

ShortLoom writes, voices and renders YouTube Shorts, and sends each one to you on Telegram. Nothing is published until you tap **Approve**.

Setup takes under an hour. Everything used here has a free tier.

## 1. Install

You need Python 3.11 or newer.

```bash
git clone https://github.com/utsanjan/shortloom.git
cd shortloom
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
pip install --no-deps -e .
cp .env.example .env
```

The voice and speech models (about 260 MB) download themselves on the first run.

The command-line tool is called `autopilot`, so every command below starts with `python -m autopilot`.

## 2. Describe your channel

Open `config/channel.yaml` and replace every `<...>` placeholder. The opinions matter most: each script is built around one of them, so write things you really think. Aim for ten or more.

## 3. Get the keys

Put each one in `.env`.

| Variable | Where to get it |
|---|---|
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) |
| `GROQ_API_KEY` | [Groq console](https://console.groq.com/keys) |
| `PEXELS_API_KEY` | [Pexels API](https://www.pexels.com/api/) |
| `PIXABAY_API_KEY` | [Pixabay API docs](https://pixabay.com/api/docs/), shown once you're logged in |
| `TELEGRAM_BOT_TOKEN` | Message [@BotFather](https://t.me/BotFather) and send `/newbot` |
| `TELEGRAM_CHAT_ID` | Send your new bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `message.chat.id` |

On Gemini's free tier, Google may use your prompts to improve its products.

## 4. Connect YouTube

You can skip this and start in manual mode, where the bot sends you each approved file with its title, description and tags to upload yourself.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project. Enable **YouTube Data API v3** and **YouTube Analytics API**.
2. Set up the OAuth consent screen and add your Google account as a test user. Then set the publishing status to **In production**. If you leave it in Testing, the sign-in expires every 7 days.
3. Create an OAuth client of type **Desktop app**. Put its ID and secret in `.env` as `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET`.
4. Run `python scripts/get_youtube_token.py`. Google will warn that the app is unverified, which is expected because you're its only user. Save the printed token as `YOUTUBE_REFRESH_TOKEN`.
5. Set `UPLOAD_MODE=api`.

You don't need YouTube's API audit. Until 2 November 2026, videos uploaded by unaudited projects were locked to private, but [YouTube has removed that rule](https://developers.google.com/youtube/v3/revision_history). The default limit is [100 uploads a day](https://developers.google.com/youtube/v3/determine_quota_cost).

## 5. Add music

Download 10 to 20 tracks from the [YouTube Audio Library](https://studio.youtube.com/), then send them to your bot as audio files of up to 20 MB each. The bot picks them up the next time `review` runs.

For runs on your own computer, you can put tracks in `assets/music/` instead. Git ignores that folder, so GitHub Actions never sees what's in it.

## 6. Try it

```bash
python -m autopilot check
python -m autopilot produce --dry-run --stop-after script   # just a script
python -m autopilot produce --dry-run                       # a full video in output/
python -m autopilot produce --count 1                       # sends it to Telegram
python -m autopilot review                                  # reads your button presses
python -m autopilot upload-due                              # sends out what you approved
```

Dry runs never send or upload anything, but their jobs are saved. A later `produce` will finish them and send them to you.

## 7. Put it on a schedule

1. Push the repo to GitHub.
2. Under **Settings → Secrets and variables → Actions**, add every key from `.env` as a **secret**, except `UPLOAD_MODE` and `FFMPEG_BIN`.
3. On the **Variables** tab, add `UPLOAD_MODE` (`manual` or `api`).
4. Open **Actions → Produce videos → Run workflow** to test it. Approve the video on Telegram, then run **Review and upload**.
5. When that works, add the variable `AUTOPILOT_ENABLED` with the value `true`. Scheduled runs stay off until you do.

**Public or private repo?** Checking Telegram every 15 minutes takes about 2,900 runs a month. A public repo has unlimited minutes. A private one gets 2,000 a month, which producing videos also uses, so change the schedule in `review.yml` to every two or three hours. In a public repo, anyone can see your config, scripts, ideas and stats on the `state` branch, and any signed-in GitHub user can download videos you haven't published yet. Your keys stay private either way.

If you used the pipeline on your computer first, its `state/` folder isn't shared with GitHub. Don't run both at once, because they would compete for the same Telegram messages.

## Every day

Review what arrives, and send ideas. Button presses take effect the next time the review workflow runs, usually within 15 to 30 minutes.

| Send the bot | What happens |
|---|---|
| `idea: ...` | Saved, and used before any generated topic |
| `/status` | Shows the queue and upcoming publish times |
| `/next` | Makes a video now |
| `/pause`, `/resume` | Stops or restarts producing and uploading |
| An audio file | Added to the music library |
| A voice note | Used as the voiceover, if `voice_mode` is `own` |
| A YouTube link | Manual mode only: links your upload to its stats |

Send links in the order you were sent the videos, because each link goes to the oldest video without one.

## When something breaks

- `python -m autopilot check` shows what's wrong with each key or tool.
- The bot tells you when a job has failed three times. `python -m autopilot run-job <id>` retries it.
- **A model is unavailable:** change its name in `config/settings.yaml`.
- **YouTube sign-in failed:** run `get_youtube_token.py` again, and check that the consent screen is set to In production.
- **Rendered file is gone:** GitHub keeps videos for 14 days, so review them before then.

## Licenses

The fonts in `assets/fonts` (Montserrat and Inter) are under the SIL Open Font License. The voice model is Kokoro-82M, under Apache 2.0.

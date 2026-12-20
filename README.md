<div align="center">

<img src="docs/logo.svg" width="112" alt="ShortLoom logo">

# ShortLoom

[![License: MIT](https://img.shields.io/badge/License-MIT-2E9E7A)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-4C7DE6?logo=python&logoColor=white)
![Made for YouTube Shorts](https://img.shields.io/badge/Made%20for-YouTube%20Shorts-D9733B?logo=youtubeshorts&logoColor=white)

**Turns the day's tech news into YouTube Shorts.**<br>
Free, self-hosted pipeline that writes, voices, and edits,<br>
then waits for your one-tap Telegram approval before posting.

</div>

---

## How it works

It's set up for AI and tech news:

1. Twice a day, it reads six news sources and picks stories that matter to your audience.
2. It traces each story to its original source, such as a company announcement or government notice.
3. It sends you the story with three possible takes. You tap one, or reply with your own.
4. It writes the script from the original source, and checks every number against it.
5. It makes the video: animated graphics for key numbers, changes, dates and quotes, and stock footage for the rest. If no clip fits, it draws an illustration.
6. It edits for pace: a new picture every few seconds, zooms that land on spoken words, animated transitions, sound effects, and an ending that leads back into the opening.
7. You get the finished video to approve.

Once enough videos are out, your own watch-time numbers guide the next scripts: the writer sees which openings held viewers and which lost them.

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

```bash
cp -n config/channel.example.yaml config/channel.yaml
```

Open `config/channel.yaml` and replace every `<...>` placeholder. Git ignores this file, so it stays off GitHub. News videos use the take you pick for each story. The opinions in this file are for videos made from your own ideas, so write things you really think.

News sources are listed under `news` in `config/settings.yaml`. To make evergreen videos instead, set `enabled: false` there.

For calmer videos, set a style's `transition` to `smooth`, `fade` or `cut` in `config/channel.yaml`, or turn off `sound_effects` or lower `voice_speed` in `config/settings.yaml`.

## 3. Get the keys

Put each one in `.env`.

| Variable | Where to get it |
|---|---|
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) |
| `GROQ_API_KEY` | [Groq console](https://console.groq.com/keys) |
| `COVERR_API_KEY` | [Coverr](https://coverr.co/developers): sign up, then create an application. Free, no card needed |
| `PIXABAY_API_KEY` | [Pixabay API page](https://pixabay.com/api/docs/): log in, and the key appears under **Parameters**. Used when Coverr has nothing that fits |
| `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` | Optional, for AI illustrations. In the [Cloudflare dashboard](https://dash.cloudflare.com/), open **Workers AI → Use REST API**, choose **Create a Workers AI API Token**, and copy both values. The free plan is enough |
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
python -m autopilot news --headlines   # what the sources have right now
python -m autopilot news --dry-run     # the stories it would offer, with takes
python -m autopilot produce            # sends stories to Telegram
python -m autopilot review             # reads what you tapped
python -m autopilot produce            # makes the video and sends it to you
python -m autopilot review             # reads your approval
python -m autopilot upload-due         # sends out what you approved
```

`--dry-run` works on every command and never sends or uploads anything. Videos from `produce --dry-run` are saved, so a later `produce` will finish them and send them to you.

## 7. Put it on a schedule

The repo can be public. Your channel settings, scripts, ideas, story choices and unpublished videos are encrypted, and the workflow logs leave out titles and scripts.

1. Run `python -m autopilot new-key` and save the result somewhere safe, such as a password manager. Without it, the saved state can't be opened.
2. Push the repo to GitHub.
3. Under **Settings → Secrets and variables → Actions**, add these **secrets**:
   - every key from `.env`, except `UPLOAD_MODE` and `FFMPEG_BIN`
   - `AUTOPILOT_KEY`: the key from step 1
   - `CHANNEL_YAML`: the full contents of your `config/channel.yaml`. Update this secret whenever you change the file.
4. On the **Variables** tab, add `UPLOAD_MODE` (`manual` or `api`).
5. Run **Actions → Produce videos → Run workflow**. Pick a take on Telegram, then run **Review and upload**, which starts the video. Approve it, then run **Review and upload** again.
6. When that works, add the variable `AUTOPILOT_ENABLED` with the value `true`. Scheduled runs stay off until you do.

A private repo also works, but it only gets 2,000 free minutes a month. Change the schedule in `review.yml` to every two or three hours.

If you used the pipeline on your computer first, its `state/` folder isn't shared with GitHub. Don't run both at once, because they would compete for the same Telegram messages.

## Every day

Pick a take on the stories that arrive, and review the finished videos. Taps take effect the next time the review workflow runs, usually within 15 to 30 minutes. Stories expire after 48 hours.

**Before you approve a news video, open the source link in the message.** Numbers are checked automatically, and names that aren't in the source are flagged, but a script can still get the meaning wrong.

An approved news video goes live about 30 minutes after it uploads. Other videos wait for your next publish slot.

| Send the bot | What happens |
|---|---|
| A tap on a story | Makes the video with that take, or skips the story |
| A reply to a story | Uses your own take, or the source you link to |
| `idea: ...` | Saved, and used before news stories |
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
- **No stories arrive:** run `python -m autopilot news --headlines` to see whether the sources are working.
- **AUTOPILOT_KEY does not match:** the secret changed. Put the original key back, or delete the `state` branch to start fresh.
- **Rendered file is gone:** GitHub keeps videos for 14 days, so review them before then.

## Using other sites' news

The pipeline uses news sites to find stories and takes the facts from original sources. It never uses their images, rejects scripts that copy their wording, and credits the source on screen and in the description.

Sites under `avoid_domains` are never read automatically, because their terms rule out commercial or AI use. Read the terms of the sites you do use before you monetize the channel.

## Licenses

ShortLoom is under the [MIT License](LICENSE).

These parts have their own licenses: the fonts in `assets/fonts` (Montserrat and Inter) are under the SIL Open Font License, and the Kokoro-82M voice model is under Apache 2.0.

Stock footage: [Videos by Coverr](https://coverr.co), under the [Coverr License](https://coverr.co/license), and videos from [Pixabay](https://pixabay.com), under the [Pixabay Content License](https://pixabay.com/service/license-summary/). Each source a video uses is credited in its description automatically. Coverr's free API requires that credit, so keep it there if you edit the description.

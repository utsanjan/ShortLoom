<div align="center">

<img src="docs/logo.svg" width="112" alt="ShortLoom logo">

# ShortLoom

[![License: MIT](https://img.shields.io/badge/License-MIT-2E9E7A)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-D9733B?logo=python&logoColor=white)
![Approve on Telegram](https://img.shields.io/badge/Approve%20on-Telegram-4C7DE6?logo=telegram&logoColor=white)

**Turns true stories into short vertical videos.**<br>
Free, self-hosted pipeline that writes, voices, and edits,<br>
then waits for your one-tap approval, or posts by itself.

</div>

---

## How it works

It's set up for true stories, told in under a minute:

1. Twice a day, it reads news feeds, Wikipedia articles and closed US court cases on the topics you choose, and picks the stories a stranger would stop for.
2. It sends you each story with up to three takes, each on its own button. You tap one, or reply with your own.
3. It writes the narration, edits it, and checks it against the article sentence by sentence. Anything it can't confirm is fixed, or pointed out to you.
4. It plans a picture for every line: ink drawings, stock footage, animated numbers, dates and quotes, and chalk line animations.
5. It prints everything in the same style: solid black, white and one accent color. Footage turns into halftone dots, so clips from anywhere look like one channel.
6. It edits for pace: a new picture every few seconds, zooms that land on spoken words, facts stamped on the picture, sound effects, and an ending that leads back into the opening.
7. You get the finished video to approve. It then goes out at your publish time, on every account you connected.

Once enough videos are out, your own watch-time numbers guide the next scripts: the writer sees which openings held viewers and which lost them.

Setup takes under an hour. Everything used here has a free tier.

## 1. Install

You need Python 3.11 or newer.

```bash
git clone https://github.com/utsanjan/ShortLoom.git
cd ShortLoom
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

Open `config/channel.yaml` and replace every `<...>` placeholder. Git ignores this file, so it stays off GitHub. Each story uses the take you pick for it, so you can leave `opinions` empty unless you turn stories off.

The stories come from Wikipedia categories, closed US court cases and a news feed, all listed under `stories` in `config/settings.yaml`. Change them to cover another subject, such as shipwrecks or art thefts, and adjust the niche and formats in `config/channel.yaml` to match. You can also add more news feeds there. With `enabled: false`, the channel makes up its own topics.

To change the color, set `accent_color` in `config/channel.yaml`. Everything else on screen stays black and white. For calmer videos, turn off `sound_effects` or lower `voice_speed` in `config/settings.yaml`.

## 3. Get the keys

Put each one in `.env`.

| Variable | Where to get it |
|---|---|
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) |
| `GROQ_API_KEY` | [Groq console](https://console.groq.com/keys) |
| `COVERR_API_KEY` | [Coverr](https://coverr.co/developers): sign up, then create an application. Free, no card needed |
| `PIXABAY_API_KEY` | [Pixabay API page](https://pixabay.com/api/docs/): log in, and the key appears under **Parameters**. Used when Coverr has nothing that fits |
| `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN` | For the ink drawings. Without them, scenes use footage and line animations instead. In the [Cloudflare dashboard](https://dash.cloudflare.com/), open **Workers AI → Use REST API**, choose **Create a Workers AI API Token**, and copy both values. The free plan is enough |
| `TELEGRAM_BOT_TOKEN` | Message [@BotFather](https://t.me/BotFather) and send `/newbot` |
| `TELEGRAM_CHAT_ID` | Send your new bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `message.chat.id`. Do this before setting up the relay (step 9), which takes over those messages |

On Gemini's free tier, Google may use your prompts to improve its products.

Gemini's better models only answer 20 free requests a day each. That's why `config/settings.yaml` lists several models: when one is busy or used up, the next takes over. A video needs 5 to 9 requests.

## 4. Connect your accounts

### Google

You can skip this and start in manual mode, where the bot sends you each approved file with its title, description and tags to upload yourself.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project. Enable **YouTube Data API v3** and **YouTube Analytics API**.
2. Set up the OAuth consent screen and add your Google account as a test user. Then set the publishing status to **In production**. If you leave it in Testing, the sign-in expires every 7 days.
3. Create an OAuth client of type **Desktop app**. Put its ID and secret in `.env` as `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET`.
4. Run `python scripts/get_youtube_token.py`. Google will warn that the app is unverified, which is expected because you're its only user. Save the printed token as `YOUTUBE_REFRESH_TOKEN`. Besides uploading and reading stats, it asks to manage your videos, so that 🗑 Cancel can delete a scheduled upload. If you made your token before Cancel existed, run the script again and save the new token in `.env` and in GitHub secrets.
5. Set `UPLOAD_MODE=api`.

You don't need YouTube's API audit. Until 2 November 2026, videos uploaded by unaudited projects were locked to private, but [YouTube has removed that rule](https://developers.google.com/youtube/v3/revision_history). The default limit is [100 uploads a day](https://developers.google.com/youtube/v3/determine_quota_cost).

### Meta (optional)

Each approved video can also go out as a Reel on your Facebook Page and on the Instagram account linked to it, at the same time as on YouTube. Facebook schedules it ahead; Instagram can't, so its Reel is posted at that time by the next review run. It's free, and needs an Instagram professional account (Business or Creator) linked to a Facebook Page. Meta can't post to a personal Facebook profile.

1. On [Meta for Developers](https://developers.facebook.com/apps/), create an app of type **Business**, and add the products **Facebook Login for Business** and **Instagram**.
2. Under **App settings → Basic**, copy the app ID and secret into `.env` as `META_APP_ID` and `META_APP_SECRET`. Fill in the privacy policy URL with this repo's [PRIVACY.md](PRIVACY.md), then switch the app to **Live**. In development mode, Facebook posts are visible only to you.
3. Open the [Graph API Explorer](https://developers.facebook.com/tools/explorer/), pick your app, and add the permissions `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`, `instagram_content_publish` and `business_management`. Click **Generate Access Token**, and tick your Page and Instagram account when asked. Put the token in `.env` as `META_USER_TOKEN`.
4. Run `python scripts/get_meta_token.py`. It swaps that one-hour token for a Page token that doesn't expire, and saves `META_PAGE_ID`, `META_PAGE_TOKEN` and `META_IG_USER_ID` to `.env`.
5. Run `python -m autopilot check`, and add those three to your GitHub secrets.

You don't need Meta's app review for your own Page and account. To stop posting to one of them, set `share.instagram` or `share.facebook` to `false` in `config/settings.yaml`. If you change your Facebook password, run steps 3 and 4 again.

## 5. Watermark

To put your logo in the top-right corner of every video, save it as `assets/brand/watermark.png`: white on a transparent background, with a thin black outline so it shows on white footage too, about 280 pixels wide. It's shown 56 pixels wide at 60% strength. Git ignores the folder, so your logo never reaches the public repo. GitHub gets it from a secret instead (step 8).

## 6. Music

There's nothing to set up. `config/settings.yaml` lists eight dark, tense tracks by [Kevin MacLeod](https://incompetech.com/music/royalty-free/faq.html). Each one is downloaded when it's first used, and credited in the video's description, because its [license](https://creativecommons.org/licenses/by/4.0/) asks for that. Keep the credit if you edit the description.

To add your own, send them to your bot as audio files of up to 20 MB each, or put them in `assets/music/` for runs on your own computer. Git ignores that folder, so GitHub Actions never sees what's in it. Tracks that aren't listed in `settings.yaml` get no credit, so use ones that don't need it, such as those marked "Attribution not required" in the [YouTube Audio Library](https://studio.youtube.com/).

## 7. Try it

```bash
python -m autopilot check
python -m autopilot stories --list      # articles it could choose from
python -m autopilot stories --dry-run   # the stories it would offer, with takes
python -m autopilot produce             # sends stories to Telegram
python -m autopilot review              # reads what you tapped
python -m autopilot produce             # makes the video and sends it to you
python -m autopilot review              # reads your approval
python -m autopilot upload-due          # sends out what you approved
```

`--dry-run` works on every command and never sends or uploads anything. Videos from `produce --dry-run` are saved, so a later `produce` will finish them and send them to you.

## 8. Put it on a schedule

The repo can be public. Your channel settings, scripts, ideas, story choices and unpublished videos are encrypted, and the workflow logs leave out titles and scripts.

1. Run `python -m autopilot new-key` and save the result somewhere safe, such as a password manager. Without it, the saved state can't be opened.
2. Push the repo to GitHub.
3. Under **Settings → Secrets and variables → Actions**, add these **secrets**:
   - every key from `.env`, except `UPLOAD_MODE` and `FFMPEG_BIN`, and the ones only your computer uses: `META_APP_ID`, `META_APP_SECRET`, `GITHUB_DISPATCH_TOKEN` and `TELEGRAM_WEBHOOK_SECRET`
   - `AUTOPILOT_KEY`: the key from step 1
   - `CHANNEL_YAML`: the full contents of your `config/channel.yaml`. Update this secret whenever you change the file.
   - `WATERMARK_PNG`, if you use a watermark: run `base64 -i assets/brand/watermark.png | pbcopy` and paste the result.
4. On the **Variables** tab, add `UPLOAD_MODE` (`manual` or `api`).
5. Run **Actions → Produce videos → Run workflow**, and pick a take on Telegram. With the relay (step 9), each tap starts the next run by itself. Without it, run **Review and upload** after each tap: once to start the video, and again after you approve it.
6. When that works, add the variable `AUTOPILOT_ENABLED` with the value `true`. Scheduled runs stay off until you do. They make new videos twice a day, and post to accounts that can't schedule at their publish time.

A private repo also works, but it only gets 2,000 free minutes a month. Change the schedule in `review.yml` to every two or three hours.

If you used the pipeline on your computer first, its `state/` folder isn't shared with GitHub. Don't run both at once, because they would compete for the same Telegram messages.

## 9. Make taps work instantly

Telegram throws away button taps that nobody collects within a few minutes, and GitHub only runs every 15 minutes or so. A small relay on your Cloudflare account fixes both: it takes every tap the moment you make it, answers straight away, and starts the review workflow. It's free, and it uses the same Cloudflare account as the drawings.

1. Install [Node.js](https://nodejs.org/), then sign in to Cloudflare once:
   ```bash
   npx wrangler login
   ```
2. Create a GitHub token, so the relay can start the review workflow: open [fine-grained tokens](https://github.com/settings/personal-access-tokens/new), choose **Only select repositories** and pick your repo, then under **Repository permissions** set **Actions** to **Read and write**. Put it in `.env` as `GITHUB_DISPATCH_TOKEN`. It only goes to Cloudflare, not to GitHub secrets.
3. Run the setup. It deploys the relay, points your bot at it, and adds `TELEGRAM_RELAY_URL` and `TELEGRAM_RELAY_KEY` to `.env`:
   ```bash
   python scripts/setup_relay.py
   ```
4. Add `TELEGRAM_RELAY_URL` and `TELEGRAM_RELAY_KEY` to your GitHub secrets.

Your bot then answers each tap at once, and its full reply follows within a minute or two. To go back to plain Telegram, run `python scripts/setup_relay.py --remove`. When the GitHub token expires, make a new one and run the setup again.

## Every day

Pick a take on the stories that arrive, and review the finished videos. With the relay (step 9), each tap is answered at once and takes effect within a minute or two. Without it, taps wait for the next scheduled review, and Telegram may drop them. Stories you don't answer are dropped after 5 days (`keep_days`). If nothing is lined up for the next publish time, the bot reminds you once a day.

**Before you approve a video, open the source link in the message.** Numbers are checked automatically, and an AI compares every sentence with the source, but it can still miss a wrong meaning. These stories are about real people, so be sure about anything that makes someone look guilty.

While a video is made, one message shows how far along it is. If it fails, the bot says why and what to do, with a **🔁 Try again** button.

Approved videos go out at your next publish slot, on every account you connected. The bot sends you a link to each post. Changed your mind? **↩️ Undo** under the approval puts the video back in review, and **🗑 Cancel** under the upload notice takes it down everywhere before it goes live. If you add news feeds, set `publish: "soon"` in `config/settings.yaml` to publish about 30 minutes after the upload instead.

| Send the bot | What happens |
|---|---|
| A tap on a story | Makes the video with that take, or skips the story |
| A reply to a story | Uses your own take, or the source you link to |
| `idea: ...` | Saved, and used before the stories |
| `/help` | Explains every button, command and message the bot understands, and adds the 📊 Status, 🎬 Make one, 🤖 Mode and 📖 Help buttons under the text box |
| `/status` | What's going live and when, what waits for you, and any problems, with buttons to make a video, pause or change mode |
| `/stories` | Points at each story still waiting for a take, and when it's dropped |
| `/auto` | Shows automatic mode, with buttons to switch between full autopilot, auto-approve and off |
| `/next` | Makes a video now |
| `/pause`, `/resume` | Stops or restarts producing and uploading |
| An audio file | Added to the music library |
| A voice note | Used as the voiceover, if `voice_mode` is `own` |
| A YouTube link | Manual mode only: links your upload to its stats |

Send links in the order you were sent the videos, because each link goes to the oldest video without one.

### Automatic mode

Send `/auto` to your bot and pick one of two modes. Both are off until you turn them on, and `/auto` turns them off again.

- **🤖 Full autopilot** (`/auto on`): ShortLoom picks the stories and takes itself, and publishes at your usual times without asking, up to `max_videos_per_day`. Nothing needs you.
- **✅ Auto-approve** (`/auto approve`): you still pick a take for each story, but the finished video goes out at its publish time without your tap.

Either way you still get every video on Telegram, so you can see what went out.

- A video with a ⚠️ warning still waits for your tap, because nobody else would check it. The next videos go ahead without it.
- It needs `UPLOAD_MODE=api`. In manual mode, the bot can only send you the files.
- Uploads stay private until their publish time, so you can still tap 🗑 Cancel before then. That deletes the upload on YouTube and the scheduled Reel on Facebook, and Instagram never gets it.
- Platforms such as YouTube don't pay for [mass-produced videos](https://support.google.com/youtube/answer/1311392), and automatic videos carry no opinion you picked yourself. Choosing takes yourself is safer if you want to earn from the channel.

## When something breaks

- `python -m autopilot check` shows what's wrong with each key or tool.
- The bot tells you when a job has failed three times. `python -m autopilot run-job <id>` retries it.
- **A model is unavailable:** remove it from the list in `config/settings.yaml`, or replace it with a newer one.
- **YouTube sign-in failed:** run `get_youtube_token.py` again, and check that the consent screen is set to In production.
- **No stories arrive:** run `python -m autopilot stories --list` to see whether the sources are working.
- **AUTOPILOT_KEY does not match:** the secret changed. Put the original key back, or delete the `state` branch to start fresh.
- **Rendered file is gone:** GitHub keeps videos for 14 days, so review them before then. 🔁 Try again makes it again.
- **Taps don't do anything:** run `python -m autopilot check`. If the relay is down, run `python scripts/setup_relay.py` again. If the GitHub token has expired, make a new one first (step 9).
- **Posting to Meta fails:** the bot tells you after three tries, and your other accounts aren't affected. Run `python -m autopilot check`. If the Meta token stopped working, for example after a password change, redo steps 3 and 4 of "Meta (optional)" in step 4.

## Where the stories come from

Facts are free for anyone to retell, but Wikipedia's wording is licensed ([CC BY-SA](https://en.wikipedia.org/wiki/Wikipedia:Reusing_Wikipedia_content)). So ShortLoom takes only the facts, rejects scripts that copy the wording, and names its source on screen and in the description. It asks for a few articles at a time, and waits when Wikipedia asks it to.

Press releases of the US Justice Department are [in the public domain](https://www.justice.gov/legalpolicies). ShortLoom only uses cases that ended in a guilty plea or a sentence, and waits 10 seconds between requests, as the site asks.

If you add news feeds, it uses them to find stories and takes the facts from the original source. It never uses their images. Sites under `avoid_domains` are never read automatically, because their terms rule out commercial or AI use. Read the terms of the sites you do use before you monetize the channel.

## Privacy

The [privacy policy](PRIVACY.md) explains what ShortLoom can access on the accounts you connect, and where that data goes. Google and Meta ask for its link when you set up their apps.

## Licenses

ShortLoom is under the [MIT License](LICENSE).

These parts have their own licenses: the fonts in `assets/fonts` (Anton and Poppins) are under the SIL Open Font License, and the Kokoro-82M voice model is under Apache 2.0.

Music: tracks by [Kevin MacLeod](https://incompetech.com), under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), credited in each video's description.

Stock footage: [Videos by Coverr](https://coverr.co), under the [Coverr License](https://coverr.co/license), and videos from [Pixabay](https://pixabay.com), under the [Pixabay Content License](https://pixabay.com/service/license-summary/). Each source a video uses is credited in its description automatically. Coverr's free API requires that credit, so keep it there if you edit the description.
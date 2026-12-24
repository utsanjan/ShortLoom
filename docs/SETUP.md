# ShortLoom setup and technical guide

This guide covers everything you do once, on your own computer: installing ShortLoom, getting the free keys, connecting your accounts, and putting it on GitHub so it runs by itself. It takes under an hour. For what ShortLoom does and how to use it every day, see the [README](../README.md).

1. [Install](#1-install)
2. [Describe your channel](#2-describe-your-channel)
3. [Get the keys](#3-get-the-keys)
4. [Connect your accounts](#4-connect-your-accounts)
5. [Watermark](#5-watermark)
6. [Music](#6-music)
7. [Try it](#7-try-it)
8. [Put it on a schedule](#8-put-it-on-a-schedule)
9. [Make taps work instantly](#9-make-taps-work-instantly)
10. [When something breaks](#10-when-something-breaks)
11. [Where the stories come from](#11-where-the-stories-come-from-and-the-rules-it-follows)
12. [Settings you may want to change](#12-settings-you-may-want-to-change)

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

For the voice with feeling, which tells each story instead of reading every line with the same melody, also install:

```bash
scripts/install_voice.sh
```

It installs PyTorch, then Chatterbox Turbo through a fork of chatterbox-light pinned to one commit, the same way GitHub does. To use a newer commit, change it in that script. Its model is about 3 GB, and it takes a few minutes a video. Without it, the plain voice speaks.

To have the videos speak in your own voice, record 10 to 15 seconds of yourself telling a story the way you would in a video, in a quiet room, with no music. Then run:

```bash
python -m autopilot voice-clip recording.m4a
```

Commit `assets/voice/clip.wav.enc`: it's your recording, encrypted with your `AUTOPILOT_KEY` (step 8), so GitHub can use it and nobody else can. The recording itself never leaves your computer. Every video is brought to the pace set by `voice_speed`, so scripts keep their length. If your voice can't be made in a run, the video waits for the next run instead of being read by another voice. To go back to the narrator, run `python -m autopilot voice-clip --off` and commit the deletion.

The command-line tool is called `autopilot`, so every command below starts with `python -m autopilot`.

## 2. Describe your channel

```bash
cp -n config/channel.example.yaml config/channel.yaml
```

Open `config/channel.yaml` and replace every `<...>` placeholder. Git ignores this file, so it stays off GitHub. Each story uses the take you pick for it, so you can leave `opinions` empty unless you turn stories off.

The stories come from Wikipedia categories, closed US court cases and a news feed, all listed under `stories` in `config/settings.yaml`. Change them to cover another subject, such as shipwrecks or art thefts, and adjust the niche and formats in `config/channel.yaml` to match. You can also add more news feeds there. With `enabled: false`, the channel makes up its own topics.

Two optional settings in `config/channel.yaml` steer the stories. `favor` names stories your viewers care most about, such as "stories set in India": the picker rates them one point higher. A format with `only_for`, such as the example's `the_scam`, is used only for the stories it suits, and goes first for them. The other formats keep rotating.

To change the color, set `accent_color` in `config/channel.yaml`. Everything else on screen stays black and white. For calmer videos, turn off `sound_effects` in `config/settings.yaml`.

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

Instagram Reels also go on your profile grid and in your followers' feeds, with a cover made for the grid. It's laid out like a 1080 by 1440 news post: a picture from the video that fades into dark grey, a "TRUE STORY" tag, the hook as the headline and your logo in the bottom-left corner. Everything on it stays inside the part of the cover the grid shows, and the picture starts at the top, so the full cover in the Reels tab has no empty band. To put your logo on it, run `python -m autopilot cover-logo logo.png` with a PNG on a transparent background, and commit `assets/cover/logo.png.enc`: like your voice, only an encrypted copy goes into the repo, which `AUTOPILOT_KEY` opens. Without it, the cover uses your watermark. Meta takes a cover only from a link, so ShortLoom uploads it to your Page as a hidden photo, which never appears on the Page, and deletes it once Instagram has its copy. If the cover can't be made, the Reel uses the moment its hook is on screen. The same cover becomes the thumbnail on YouTube and Facebook, also for videos scheduled before covers existed and those that went live in the past week. YouTube takes it about ten minutes after the upload, once the video is processed, and only on a channel verified with a phone number (youtube.com/verify). Facebook may refuse thumbnails for Reels; the bot tells you once if either refuses. Set `share.instagram_feed` to `false` to keep Reels in the Reels tab only.

Once a Reel is live, ShortLoom also:

- **Puts a teaser in the story.** The first few scenes, cut before the answer, then a card: "Full story on my profile". A story posted through Meta's API can't link to the Reel, and a full copy would use up the views the Reel needs. Meta's docs say only Business accounts can post Instagram stories through the API, so with a Creator account only Facebook gets the teaser. The bot tells you once if Instagram refuses.
- **Asks a question in the comments,** written with the title. YouTube gets it too, about five minutes after the video goes public. Nobody can pin a comment through the API, so pin it yourself if you like.
- **Reads each Reel's numbers** on Instagram and Facebook, for the weekly summary and to learn from them (section 13). On Facebook these are the public view, like and comment counts, which need no extra permission.

1. On [Meta for Developers](https://developers.facebook.com/apps/), create an app of type **Business**, and add the products **Facebook Login for Business** and **Instagram**.
2. Under **App settings → Basic**, copy the app ID and secret into `.env` as `META_APP_ID` and `META_APP_SECRET`. Fill in the privacy policy URL with this repo's [PRIVACY.md](../PRIVACY.md), then switch the app to **Live**. In development mode, Facebook posts are visible only to you.
3. Open the [Graph API Explorer](https://developers.facebook.com/tools/explorer/), pick your app, and add the permissions `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `pages_manage_engagement`, `instagram_basic`, `instagram_content_publish`, `instagram_manage_comments`, `instagram_manage_insights` and `business_management`. The comments and Instagram numbers need the three `manage_engagement`, `manage_comments` and `manage_insights` ones; without them, everything else still works, and the bot tells you once what's missing. Click **Generate Access Token**, and tick your Page and Instagram account when asked. Put the token in `.env` as `META_USER_TOKEN`.
4. Run `python scripts/get_meta_token.py`. It swaps that one-hour token for a Page token that doesn't expire, and saves `META_PAGE_ID`, `META_PAGE_TOKEN` and `META_IG_USER_ID` to `.env`.
5. Run `python -m autopilot check`, and add those three to your GitHub secrets.

You don't need Meta's app review for your own Page and account. To stop posting to one of them, set `share.instagram` or `share.facebook` to `false` in `config/settings.yaml`. If you change your Facebook password, or a token from before these permissions existed lacks one, run steps 3 and 4 again and update `META_PAGE_TOKEN` in your GitHub secrets.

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

The repo can be public. Your channel settings, scripts, ideas, story choices, voice recording and unpublished videos are encrypted, and the workflow logs leave out titles and scripts.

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

A private repo also works, but it only gets 2,000 free minutes a month, and making videos with the voice with feeling takes about half an hour a run. Change the schedule in `review.yml` to every two or three hours.

Two more workflows check the code. **Check** runs the tests on every push. **Voice check** installs the voice with feeling and reads two lines with it, when the voice code changes and every Monday. It uses a stand-in voice, so your recording stays encrypted. If either one fails, GitHub emails you, and the next scheduled videos would likely fail the same way.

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

Your bot then answers each tap at once, shows "typing…" when you send a message, and its full reply follows within a minute or two. To go back to plain Telegram, run `python scripts/setup_relay.py --remove`. When the GitHub token expires, make a new one and run the setup again.

## 10. When something breaks

- `python -m autopilot check` shows what's wrong with each key or tool.
- The bot tells you when a job has failed three times. `python -m autopilot run-job <id>` retries it.
- **A model is unavailable:** remove it from the list in `config/settings.yaml`, or replace it with a newer one.
- **YouTube sign-in failed:** run `get_youtube_token.py` again, and check that the consent screen is set to In production.
- **No stories arrive:** run `python -m autopilot stories --list` to see whether the sources are working.
- **AUTOPILOT_KEY does not match:** the secret changed. Put the original key back, or delete the `state` branch to start fresh.
- **Rendered file is gone:** GitHub keeps videos for 14 days, so review them before then. 🔁 Try again makes it again.
- **Taps don't do anything:** run `python -m autopilot check`. If the relay is down, run `python scripts/setup_relay.py` again. If the GitHub token has expired, make a new one first (step 9).
- **The review message says "Plain voice in this one":** the voice with feeling couldn't speak, or it garbled the script, so the plain voice read it. The message says which. If it failed, rerun **Produce videos**. If it keeps failing, check the "Install the voice with feeling" step in its log.
- **The bot says "Your voice couldn't be made":** in your own voice, nothing else reads for you, so the video waits for the next run. If it keeps failing, check the "Install the voice with feeling" step in the log of **Produce videos**. `python -m autopilot voice-clip --off` lets the narrator read again.
- **A video waits with "Your voice read only part of the script right":** your voice slurred some words twice in a row. Listen to it before you approve, or redo it.
- **"Couldn't put the teaser in your Instagram story":** most likely your Instagram is a Creator account, which Meta's API doesn't let post stories. Switching it to Business in Instagram's settings turns it on, but Business accounts get a smaller music library for the posts you make yourself. Or set `share.stories` to `false`. Facebook's teaser isn't affected.
- **"Your Meta token needs the ... permission":** comments or Instagram numbers need a permission your token wasn't given. Redo steps 3 and 4 of "Meta (optional)" in step 4, and update `META_PAGE_TOKEN` in your GitHub secrets.
- **Check or Voice check failed:** open the run on GitHub's **Actions** tab. Voice check failing means the next videos in your own voice would fail too, so fix it, or turn on the narrator with `python -m autopilot voice-clip --off`.
- **Posting to Meta fails:** the bot tells you after three tries, and your other accounts aren't affected. Run `python -m autopilot check`. If the Meta token stopped working, for example after a password change, redo steps 3 and 4 of "Meta (optional)" in step 4.

## 11. Where the stories come from, and the rules it follows

Facts are free for anyone to retell, but Wikipedia's wording is licensed ([CC BY-SA](https://en.wikipedia.org/wiki/Wikipedia:Reusing_Wikipedia_content)). So ShortLoom takes only the facts, rejects scripts that copy the wording, and names its source on screen and in the description. It asks for a few articles at a time, and waits when Wikipedia asks it to.

Press releases of the US Justice Department are [in the public domain](https://www.justice.gov/legalpolicies). ShortLoom only uses cases that ended in a guilty plea or a sentence, and waits 10 seconds between requests, as the site asks.

If you add news feeds, it uses them to find stories and takes the facts from the original source. It never uses their images. Sites under `avoid_domains` are never read automatically, because their terms rule out commercial or AI use. Read the terms of the sites you do use before you monetize the channel.

## 12. Settings you may want to change

| What | Where |
|---|---|
| Publish time | `publish_slots` in `config/channel.yaml`, in your `timezone`. List more times than `max_videos_per_day`, and ShortLoom learns which one reaches the most people (section 13). Then update the `CHANNEL_YAML` secret on GitHub |
| Videos a day | `max_videos_per_day` in `config/channel.yaml` |
| Topics | the `stories` sources in `config/settings.yaml`, and the niche and formats in `config/channel.yaml` |
| How long a story waits for your take | `keep_days` in `config/settings.yaml` (5 days) |
| Publish news right away | `publish: "soon"` under `stories` in `config/settings.yaml` |
| Accent color | `accent_color` in `config/channel.yaml` |
| Calmer videos | `sound_effects` in `config/settings.yaml`. `voice_speed` sets the pace of the plain voice and of your own voice: the narrator with feeling keeps its own, about the same as 1.2 |
| Your own voice | Copied by the AI: `python -m autopilot voice-clip <recording>` (step 1). Recorded for each video: `voice_mode: own` in `config/channel.yaml`, and the bot sends you each script to record as a voice note |
| Instagram or Facebook off | `share.instagram` or `share.facebook` in `config/settings.yaml` |
| Story teasers or comment questions off | `share.stories` or `share.comments` in `config/settings.yaml` |
| Instagram Reels in the Reels tab only, not on the grid | `share.instagram_feed: false` in `config/settings.yaml` |
| A playlist with every new Short, so viewers who finish one find the others | `playlist` in the `channel:` section of `config/channel.yaml`: its title. Each video ShortLoom uploads goes first in it, and it's made, public, if you have none by that name. If YouTube fails, the next runs try again, up to 3 times, and the bot tells you if it still can't. Paste the changed file into the `CHANNEL_YAML` secret too. The upload permission alone can't change playlists, so this uses the permission to manage your videos from step 4. A token made before 🗑 Cancel existed lacks it: the bot tells you once, and you run `get_youtube_token.py` again |
| A word your voice says wrong, fixed for good | `persona.pronounce` in `config/channel.yaml`: the word and how it should sound, such as `Huawei: "Wah-way"`. Only the voice reads the respelling; captions and titles keep the real word. Paste the changed file into the `CHANNEL_YAML` secret |
| Teach ShortLoom in your own words | Write to the bot as you would to your editor: a word said wrong, "the music is too loud", "use more maps", a topic, a link to a video you like or an article to tell, or a reply to a video in review saying what to fix. It replies, says exactly what it changed, and gives ↩️ Undo; /notes lists everything it learned. It chats through GitHub Models, free with GitHub's own token, so your Gemini and Groq requests stay for scripts. Captions, colors and new kinds of video still need a code change |
| How the voice tells the story | `voice_pitch`, `voice_shape` and `voice_polish` under `audio:` in `config/settings.yaml`. `voice_pitch` is in semitones, below 0 deeper: -0.5 is subtle and still sounds like you, -1 starts not to. `voice_shape` reads the hook a little brisker, leaves a beat after it and a pause before the payoff, and ends a little slower. `voice_polish` makes the voice a touch clearer on phone speakers. Use `0` and `false` for the voice as it was |
| AI models | the `llm` list in `config/settings.yaml`, tried in order |

After changing `config/channel.yaml`, paste the whole file into the `CHANNEL_YAML` secret again, because GitHub reads its copy from there.

## 13. How it learns from your numbers

- **It measures every video at the same ages.** 3 hours, a day and a week after a video goes live, ShortLoom saves its views, likes and comments on YouTube, Instagram and Facebook, and on Instagram also its reach, shares, saves and the share of viewers who swiped away in the first seconds. Videos compared at the same age compare fairly; their totals don't, because older videos have had longer to collect views.
- **It finds your best publish time.** List more times than `max_videos_per_day` in `publish_slots`, for example `["13:00", "17:30", "19:00", "20:30", "22:00"]` with one video a day, and ShortLoom picks one of them for each day. At first it tries them about equally. Then the times that reached more people in a video's first day get more of the days, and the others are still tried now and then. It compares each video only with videos from the same week, so a growing channel or one viral video doesn't fool it. Expect months, not days: a video's story changes its reach far more than its time does. In simulations, a time that truly reaches 30% more people got about a quarter of the days in the first month, and half after six months. Choose only times you're happy to post at, since each one is used now and then. The weekly summary says which time leads and how often it's used.
- **It learns what works.** Openings are judged by how many viewers stayed past the first seconds, which only the opening decides. Once 6 videos have numbers, the story picker also hears which earlier stories reached the most people against your usual, and which the fewest.
- **It tells you when a video takes off.** When a video gets at least three times your usual views after 3 hours or a day, and at least 200, the bot tells you at once, so you can answer its comments while it spreads.
- **The weekly summary,** every Sunday, covers the last 28 days: the top and bottom videos, where viewers left, the strongest opening, the most shared video, your usual first day on each platform, and the best publish time so far.

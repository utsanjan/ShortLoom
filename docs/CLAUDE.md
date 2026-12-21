# ShortLoom

A Python pipeline that writes, voices and renders YouTube Shorts, sends each one to the owner on Telegram, and uploads only what they approve, to YouTube and optionally to Instagram and Facebook. `PLAN.md` is the full spec. `README.md` is for people using ShortLoom; `docs/SETUP.md` holds the setup steps and technical details.

## Hard rules (these protect monetization)

- Never publish without the owner's approval, unless they turned on automatic mode with `/auto`: full autopilot (`BotState.auto`) or auto-approve (`BotState.auto_approve`, where they still pick the takes). Both are off by default. Never turn it on for them. Even then, a video with warnings waits for them. Only jobs with status `APPROVED` may be uploaded.
- Keep variety: never repeat a format twice in a row, and reject topics too close to past ones.
- Every script includes one of the owner's takes: the one they picked for a story (in automatic mode, one of the suggested takes), `persona.opinions`, or their idea note.
- Scripts about stories use only facts from the source text. They never explain how to repeat a hack, and call someone guilty only if the source says they were convicted or admitted it. Never read `avoid_domains` automatically.
- The repo is public. Never commit or log channel settings, scripts, titles, ideas or unencrypted videos.
- Use only Coverr and Pixabay footage (never premium or AI-generated clips), our own graphics and illustrations, music the owner sent or chose in `audio.music` and OFL fonts. Keep the music credit in the description, because CC BY requires it. Keep the Coverr credit in the description, because its free API requires it.
- Set `containsSyntheticMedia` whenever the voice or visuals are AI.
- No fake experts. No medical, legal or individual financial advice.
- Everything stays free: no paid APIs or hosting.

## Commands

    source .venv/bin/activate
    pytest               # unit tests, no network
    pytest -m e2e        # renders real videos with the real models
    ruff check src tests scripts && ruff format src tests scripts
    python -m autopilot check
    python -m autopilot stories --list

## How it fits together

- `pipeline.py` moves a job through `script → voice → render → review`. Status is saved after each stage, and a resumed job rewinds if its files are gone, because CI runners start empty.
- `stories.py` finds true stories: random articles from the Wikipedia categories in `settings.yaml`, and feeds if any are listed. The LLM rates them by how likely a stranger is to stop, writes takes, and sends a card. A story becomes a job only after the owner picks a take (`READY`). An article is its own source; a headline from a feed is traced to the original. Wikipedia blocks bulk reading, so a run makes about five requests. `type: justice` reads closed cases from the US Justice Department's API, with the 10 second pause its robots.txt asks for. Don't name convicted people who aren't widely known.
- `write_script` works in two steps, because a model that writes and directs at once writes worse. First the narration: draft, one edit (`script_edit.md`), then a fact check against the source (`fact_check.md`) with up to two rounds of fixes (`script_fix.md`). What the check still can't confirm is kept in `Script.doubts` and shown on the review message. Then `plan_scenes` plans the pictures for the finished lines (`storyboard.md`). It gets what the last 10 videos drew (`recent_drawings` in `variety.py`), so it can pick new ideas.
- `facts.py` checks numbers, names and copied wording without an LLM. Wrong numbers are rejected; unknown names become warnings on the review message. Scripts use digits, so a source's "fifty" counts as 50.
- There is one look, `ink`: solid black, white and `accent_color` (#19BC9C, the owner's choice), printed like an old crime comic. `ink.py` holds the press: every picture is split into a white and an accent tone, then inked through random specks (`grain`) or a halftone screen (`dots`), so nothing in between is left. Add no gradients, greys or other colors, and don't take video colors from the logo.
- `gather_shots` in `broll.py` gives each scene a graphic, a drawing, a clip or a line animation (`plan_kinds`), so that neighbors differ and the payoff gets a drawing. If drawing fails, the scene searches footage; if no clip is found, it is drawn; the line animations always work. The look never changes, but the ideas must: a drawing that repeats one of the last 10 videos, or an earlier scene, becomes a clip or a line animation (`repeats` in `variety.py`, without an LLM). `job.drawings` keeps what each video drew.
- `illustrate.py` makes the ink drawings with Cloudflare's free allowance: 52 of 10,000 units each at 512 by 912. The model draws in red, white and black because red is easy to separate; the red becomes the accent color. The drawing then draws itself, shimmers and comes closer. Scenes take turns through five `FRAMINGS` (center, close-up, from above, low angle, far away), so the same style doesn't give the same picture; the opening always gets the center one, the strongest scroll-stopper. Drawings must be on black and must look drawn, never like a photo of the event.
- Footage comes from Coverr, then Pixabay. `build_halftone_args` prints it in black and white dots. `measure_tone` evens out dark and bright clips. The dots are 15 pixels apart at 15 frames a second: smaller ones turn to mush when YouTube compresses them.
- `graphics.py` draws the animated graphics (number, compare, list, timeline, quote). The LLM attaches them to scenes, and `graphic_problem` in `scriptwriter.py` drops any with a fact or quote that isn't in the source.
- `effects.py` plans the pace: snap zooms on spoken words, and sound effects made with NumPy, so there's nothing to license. Cuts are hard, because every kind of scene has its own entrance: drawings draw themselves, clips grow out of their dots, graphics slide in.
- The watermark is the first PNG in `assets/brand/`, which is git-ignored because the logo identifies the channel. In CI, `unseal` writes it from the `WATERMARK_PNG` secret (base64).
- `meta.py` posts approved videos as Reels on a Facebook Page and its linked Instagram account, with one Page token (Graph API, "Instagram API with Facebook Login", resumable uploads to rupload.facebook.com). Facebook is scheduled for the YouTube time; Instagram can't schedule, so `share_due` posts it once that time has passed, from `upload-due`. Each platform is tried 3 times, then I'm told. `scripts/get_meta_token.py` turns a short-lived token into a Page token that doesn't expire.
- `cards.py` makes the hook and the stamps (facts of 1 to 3 words that land on a picture), and `captions.py` the strip with the spoken words near the top.
- `motion.py` draws the line animations: thin chalk lines and one bright dot. The LLM picks one per scene from `MOTIONS` by meaning. The dot carries over between neighboring line scenes. Text, graphics and line animations are small on purpose (`SCALE`, `ROOM`, `TITLE_SIZE`), matched to the references the owner picked. Don't enlarge them to fill the frame. To add a motion, write a function that draws on a `Stage` and returns where the dot is, then describe it in `MOTIONS`.
- Colors must be converted with BT.709 and tagged (`COLORS`, `TO_VIDEO` in `utils/ffmpeg.py`, `CARD` in `render.py`), or players show a different accent color. `test_e2e.py` measures it in the finished video.
- `_lessons` adds the best and worst openings to the prompt once 6 videos have views.
- Hooks must be true and the video must deliver what they promise. Don't loosen `FILLER` or the source checks to get more clicks.
- `state/` is plain JSON locally, and git-ignored. In CI, `sealing.py` stores it as one encrypted file on the `state` branch, checked out at `sealed/`. All writes go through `State`.
- `review_bot.py` is meant to be usable without reading the README. Story buttons carry the takes' words. `/status` is written in sentences (`status_text`), and the reply keyboard (`KEYBOARD`) sends its labels as messages that `parse_update` turns into commands. `show_progress` keeps one message updated while a job runs. `cancel:` taps undo an approval (back to `IN_REVIEW`) or set `cancel_requested` on a scheduled upload, and `upload-due` then deletes it on YouTube (`DELETE_SCOPE`, which older sign-ins lack) and Facebook. Failures go through `explain`, which adds a plain-language fix from `HINTS`, and come with a `retry:` button. `nudge` reminds me once a day when nothing is lined up. When you add a button, add its answer to `reaction` in `relay/worker.js`.
- `relay/worker.js` is a Cloudflare Worker that takes Telegram's webhook. Telegram drops button taps nobody collects within minutes, so it answers each tap at once, stores the update in D1, and starts `review.yml`. `Telegram.get_updates` reads from its `/getUpdates` when `TELEGRAM_RELAY_URL` is set, with the same offset rules as Telegram. `scripts/setup_relay.py` deploys it with wrangler; your settings for it stay in the git-ignored `relay/wrangler.local.toml`. Test it with `node --test` in `relay/`.
- In CI, log arguments that are text are hidden. An error's message is shown only if its class sets `public = True`.
- `LLMClient.generate_json` validates, retries with the problems listed, then moves on to the next model in `settings.yaml`. Gemini's free plan allows only 20 requests a day for each of its better models, so there are several, and a video should take no more than about 9. The first one writes best, so `build_client` saves it for writing: other requests start with the second. Models with `writes: false` rate, check and plan, but write a script only if no other model answers: their edits made good drafts worse. A busy writer is asked again before the next one, because the first in the list writes best. Content rules belong in a `check` function, not only in the prompt.
- Errors meant for the owner subclass `AutopilotError`. Job errors and logs pass through `redact`, because some APIs put the key in the URL and the state branch may be public.
- FFmpeg needs the `subtitles` filter, which Homebrew's default build lacks. `find_ffmpeg` falls back to the copy from `imageio-ffmpeg`.

## Where the code departs from PLAN.md

- Footage comes from Coverr first, because Pexels paused new API keys in autumn 2026. The free key allows 50 requests an hour. Pixabay fills the gaps. Its rules ask for searches to be cached for 24 hours (`cache/search`, which must stay out of the Actions cache because it holds search results for unpublished scripts).
- Groq retired its free Llama models in August 2026, so the last resort is `openai/gpt-oss-120b`.
- Since 2 November 2026, YouTube no longer locks uploads from unaudited API projects to private. `UPLOAD_MODE=api` works without the audit. Uploads have their own limit of 100 a day.
- Topics are true stories from Wikipedia by default, with a take picked by the owner. Set `stories.enabled: false` for the plan's generated topics.
- `persona.opinions` may be empty while stories are on, because each story comes with a take the owner picks.
- State and videos are encrypted, and the real `channel.yaml` is git-ignored and stored as a secret, because the repo is public.
- Stories wait for a publish slot. `stories.publish: "soon"` publishes about 30 minutes after approval, for news feeds.
- Videos run 20 to 45 seconds with 6 to 12 short scenes, instead of 25 to 60 seconds with 4 to 8, because watch-through matters most.
- There is one visual style instead of several, and every scene without footage is solid black.
- Music comes from `audio.music` in `settings.yaml`, which is downloaded when first used and credited in the description. It can also be sent to the bot, since tracks in `assets/music/` are git-ignored and never reach CI.

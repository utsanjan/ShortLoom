# ShortLoom

A Python pipeline that writes, voices and renders YouTube Shorts, sends each one to the owner on Telegram, and uploads only what they approve. `PLAN.md` is the full spec; `README.md` is the setup guide.

## Hard rules (these protect monetization)

- Never publish without the owner's approval. Only jobs with status `APPROVED` may be uploaded.
- Keep variety: never repeat a format twice in a row, and reject topics too close to past ones.
- Every script includes one of the owner's takes: the one they picked for a news story, `persona.opinions`, or their idea note.
- News scripts use only facts from the source text. Never read `avoid_domains` automatically.
- The repo is public. Never commit or log channel settings, scripts, titles, ideas or unencrypted videos.
- Use only Coverr and Pixabay footage (never premium or AI-generated clips), our own graphics and illustrations, the owner's own music and OFL fonts. Keep the Coverr credit in the description, because its free API requires it.
- Set `containsSyntheticMedia` whenever the voice or visuals are AI.
- No fake experts. No medical, legal or individual financial advice.
- Everything stays free: no paid APIs or hosting.

## Commands

    source .venv/bin/activate
    pytest               # unit tests, no network
    pytest -m e2e        # renders real videos with the real models
    ruff check src tests scripts && ruff format src tests scripts
    python -m autopilot check
    python -m autopilot news --headlines

## How it fits together

- `pipeline.py` moves a job through `script → voice → render → review`. Status is saved after each stage, and a resumed job rewinds if its files are gone, because CI runners start empty.
- `news.py` collects headlines, asks the LLM which matter, traces each to its original source and sends a card. A story becomes a job only after the owner picks a take (`READY`).
- `facts.py` checks numbers, names and copied wording against the source. Wrong numbers are rejected; unknown names become warnings on the review message.
- `graphics.py` draws the animated graphics (number, compare, list, timeline, quote). The LLM attaches them to scenes, and `graphic_problem` in `scriptwriter.py` drops any with a fact or quote that isn't in the source. A scene without one uses footage from Coverr, then Pixabay, then an AI illustration from Cloudflare (`illustrate.py`, optional), then a gradient card. Illustrations must look drawn, never like a photo of the event.
- `state/` is plain JSON locally, and git-ignored. In CI, `sealing.py` stores it as one encrypted file on the `state` branch, checked out at `sealed/`. All writes go through `State`.
- In CI, log arguments that are text are hidden. An error's message is shown only if its class sets `public = True`.
- `LLMClient.generate_json` validates, retries with the problems listed, then tries the fallback provider. Content rules belong in a `check` function, not only in the prompt.
- Errors meant for the owner subclass `AutopilotError`. Job errors and logs pass through `redact`, because some APIs put the key in the URL and the state branch may be public.
- FFmpeg needs the `subtitles` filter, which Homebrew's default build lacks. `find_ffmpeg` falls back to the copy from `imageio-ffmpeg`.

## Where the code departs from PLAN.md

- Footage comes from Coverr first, because Pexels paused new API keys in autumn 2026. The free key allows 50 requests an hour. Pixabay fills the gaps. Its rules ask for searches to be cached for 24 hours (`cache/search`, which must stay out of the Actions cache because it holds search results for unpublished scripts).
- Groq retired its free Llama models in August 2026, so the fallback is `openai/gpt-oss-120b`.
- Since 2 November 2026, YouTube no longer locks uploads from unaudited API projects to private. `UPLOAD_MODE=api` works without the audit. Uploads have their own limit of 100 a day.
- Topics come from six news sources by default, with a take picked by the owner. Set `news.enabled: false` for the plan's generated topics.
- State and videos are encrypted, and the real `channel.yaml` is git-ignored and stored as a secret, because the repo is public.
- News videos publish about 30 minutes after approval instead of waiting for a slot.
- Music can also be sent to the bot, since tracks in `assets/music/` are git-ignored and never reach CI.

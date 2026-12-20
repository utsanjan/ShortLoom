# ShortLoom

A Python pipeline that writes, voices and renders YouTube Shorts, sends each one to the owner on Telegram, and uploads only what they approve. `PLAN.md` is the full spec; `README.md` is the setup guide.

## Hard rules (these protect monetization)

- Never publish without the owner's approval. Only jobs with status `APPROVED` may be uploaded.
- Keep variety: never repeat a format twice in a row, and reject topics too close to past ones.
- Every script includes one of the owner's takes, from `persona.opinions` or their idea note.
- Use only Pexels/Pixabay footage, the owner's own music and OFL fonts.
- Set `containsSyntheticMedia` whenever the voice or visuals are AI.
- No fake experts. No medical, legal or individual financial advice.
- Everything stays free: no paid APIs or hosting.

## Commands

    source .venv/bin/activate
    pytest               # unit tests, no network
    pytest -m e2e        # renders real videos with the real models
    ruff check src tests scripts && ruff format src tests scripts
    python -m autopilot check
    python -m autopilot produce --dry-run --stop-after script

## How it fits together

- `pipeline.py` moves a job through `script → voice → render → review`. Status is saved after each stage, and a resumed job rewinds if its files are gone, because CI runners start empty.
- `state/` is JSON on the `state` branch in CI, and git-ignored on `main`. All writes go through `State`.
- `LLMClient.generate_json` validates, retries with the problems listed, then tries the fallback provider. Content rules belong in a `check` function, not only in the prompt.
- Errors meant for the owner subclass `AutopilotError`. Job errors and logs pass through `redact`, because some APIs put the key in the URL and the state branch may be public.
- FFmpeg needs the `subtitles` filter, which Homebrew's default build lacks. `find_ffmpeg` falls back to the copy from `imageio-ffmpeg`.

## Where the code departs from PLAN.md

- Groq retired its free Llama models in August 2026, so the fallback is `openai/gpt-oss-120b`.
- Since 2 November 2026, YouTube no longer locks uploads from unaudited API projects to private. `UPLOAD_MODE=api` works without the audit. Uploads have their own limit of 100 a day.
- Music can also be sent to the bot, since tracks in `assets/music/` are git-ignored and never reach CI.

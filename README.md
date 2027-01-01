<div align="center">

<img src="docs/logo.svg" width="112" alt="ShortLoom logo">

# ShortLoom

[![License: MIT](https://img.shields.io/badge/License-MIT-2E9E7A)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-D9733B?logo=python&logoColor=white)
![Approve on Telegram](https://img.shields.io/badge/Approve%20on-Telegram-4C7DE6?logo=telegram&logoColor=white)

**Auto-post true stories as short vertical videos.**<br>
Free, self-hosted pipeline that writes, voices, & edits,<br>
then waits for your one-tap approval, or posts by itself.

</div>

---

## 📖 Overview

ShortLoom finds true stories, turns each one into a short vertical video with narration, captions, pictures, and music, and posts it to your channels at the time your viewers are online. You stay in charge from Telegram: pick the angle, watch the result, tap approve. Or let it run by itself. It's free to run. There's no server to rent: it runs on GitHub, and every service it uses has a free plan.

## ✨ What it does for you

- **Finds stories worth telling.** Twice a day it reads news, Wikipedia, and closed court cases on the topics you choose, and keeps the ones a stranger would stop scrolling for.
- **Lets you choose the angle.** Each story arrives with a few takes, each on its own button. Tap the one you agree with, or reply with your own.
- **Writes a script it can stand behind.** It checks every sentence against the source, and tells you anything it couldn't confirm.
- **Makes the whole video.** Voice, captions, ink drawings, stock footage, animated numbers and quotes, music and sound effects, all in one recognizable look, with your logo in the corner.
- **Posts at the right time.** Each approved video goes live at your publish time, on every account you connected.
- **Starts the conversation.** Once a video is live, it asks viewers a question in the comments, on every platform.
- **Brings followers to each new Reel.** A teaser goes to your Instagram and Facebook story: the opening scenes, then a card that sends people to your profile for the rest.
- **Gets better as you go.** It measures every video at the same ages on YouTube, Instagram and Facebook, and learns which openings stopped the scroll, which lines made people swipe away and which stories spread. Give it a few times to choose from, and it learns which publish time reaches the most people. When a video takes off, it tells you at once.

## 📅 A day with ShortLoom

1. **A story arrives on Telegram.** Read it, and tap the one you agree with.
2. **The video arrives 10 to 20 minutes later.** One message shows how far along it is while you wait.
3. **Check it and tap ✅ Approve.** Open the source link first: these are real people, so make sure the video gets them right.
4. **It goes live at your publish time.** The bot sends you a link to each post.

Changed your mind? **↩️ Undo** puts an approved video back in review, and **🗑 Cancel** takes a scheduled one down everywhere before it goes live. If something fails, the bot tells you why in plain words, with a **🔁 Try again** button.

If nothing is lined up for the next publish time, the bot reminds you once a day. Stories you don't answer are dropped after 5 days.

## 🤖 Your Telegram bot

Send `/help` once, and four buttons appear under the text box: **📊 Status**, **🎬 Make one**, **🤖 Mode** and **📖 Help**. You rarely need to type anything.

| Send the bot | What happens |
|---|---|
| A tap on a story | Makes the video with that take, or skips the story |
| A reply to a story | Uses your own take, or the source you link to |
| `idea: ...` | Saves your own topic, made before the stories |
| `/status` | What's going live and when, what waits for you, and any problems |
| `/stories` | Points at each story still waiting for a take |
| `/auto` | Switches between full autopilot, auto-approve, and off |
| `/next` | Makes a video now |
| `/pause`, `/resume` | Stops or restarts making and posting |
| `/help` | Explains every button and command |
| An audio file | Adds the track to your music |
| A voice note | Becomes the voiceover, if you record your own voice |

### Let it run by itself

Send `/auto` and pick a mode. Both are off until you turn them on.

- **🤖 Full autopilot:** ShortLoom picks the stories and takes itself, and posts at your usual times. It sends no story cards, uses the article itself when it finds no original source, and drops a story it has no source for. A video with a ⚠️ warning is remade once to fix it, if the run has time, and then goes out anyway. Nothing needs you.
- **✅ Auto-approve:** You still pick a take for each story, and the finished video goes out without your tap. A video with a ⚠️ warning waits for you.

Either way, every video still comes to you on Telegram, and you can cancel it before it goes live.

Platforms such as YouTube don't pay for [mass-produced videos](https://support.google.com/youtube/answer/1311392). If you want to earn from the channel, choosing the takes yourself is the safer way.

## 📋 What you need

- **About an hour** to set it up, on a Mac, Windows, or Linux computer. After that, your computer can stay off.
- **A Telegram account**, where you approve everything.
- **A channel to post to.** It works with YouTube, and optionally with an Instagram professional account linked to a Facebook Page.
- **Free accounts** for the AI, footage, and drawings: Google AI Studio, Groq, Coverr, Pixabay, and Cloudflare. None of them asks for a card.
- **A GitHub account**, which runs everything on a schedule for free.

## 🚀 Get started

Follow the [setup guide](docs/SETUP.md). In short:

1. Install ShortLoom and describe your channel: its topic, voice, and color.
2. Get the free keys, and connect the accounts you want to post to.
3. Add your logo and pick your music, or keep the eight dark tracks that come with it.
4. Make a test video from your computer.
5. Put it on GitHub, which then makes and posts videos on its own.
6. Set up instant taps, so the bot answers the moment you tap a button.

## 🎨 Make it yours

- **Topic:** point it at any subject with true stories behind it, such as famous hoaxes, shipwrecks, or art thefts.
- **Look:** one accent color on black and white. Pick your own color, and add your logo as a watermark.
- **Voice:** your own voice, copied from a 15-second recording, so every video sounds like you without you recording it. Or an AI narrator that tells each story with feeling, or your own voice notes from Telegram.
- **Music:** eight tracks are included and credited for you. Send your own to the bot.
- **Schedule:** choose your publish times and how many videos a day.

The [setup guide](docs/SETUP.md#12-settings-you-may-want-to-change) shows where each setting lives.

## 📰 Where the stories come from

ShortLoom retells facts, never copies wording, and names its source in every video. It only uses court cases that ended in a guilty plea or a sentence, and it never calls anyone guilty unless the source says so. More about the sources and their rules is in the [setup guide](docs/SETUP.md#11-where-the-stories-come-from-and-the-rules-it-follows).

## 🐛 If something goes wrong

- **A video failed:** the bot says what happened and what to do. Usually 🔁 Try again is enough.
- **You're not sure what's happening:** send `/status`. It lists what's coming up, what waits for you, and any problems.
- **Buttons don't do anything:** see "When something breaks" in the [setup guide](docs/SETUP.md#10-when-something-breaks).

## 📄 Licenses

ShortLoom is under the [MIT License](LICENSE).

These parts have their own licenses: the fonts in `assets/fonts` (Anton and Poppins) are under the SIL Open Font License, the Kokoro-82M voice model is under Apache 2.0, and the Chatterbox Turbo voice model is under the MIT License. Your channel settings, scripts, voice recording, and unpublished videos are encrypted, even though the code is public. The [privacy policy](PRIVACY.md) explains what ShortLoom can access on the accounts you connect, and where that data goes.

Music: tracks by [Kevin MacLeod](https://incompetech.com), under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), credited in each video's description.

Stock footage: [Videos by Coverr](https://coverr.co), under the [Coverr License](https://coverr.co/license), and videos from [Pixabay](https://pixabay.com), under the [Pixabay Content License](https://pixabay.com/service/license-summary/). Each source a video uses is credited in its description automatically. Coverr's free API requires that credit, so keep it there if you edit the description.

## 💬 Support and contact

If ShortLoom is useful to you, you can support it on [GitHub Sponsors](https://github.com/sponsors/utsanjan) or [Buy Me a Coffee](https://buymeacoffee.com/utsanjan).
- **Questions or ideas:** email [utsanjan@dynasage.com](mailto:utsanjan@dynasage.com), or join the [Discord](https://discord.gg/bvzTHWnD3n).
- **Follow me:** [Instagram](https://www.instagram.com/utsanjan/) · [YouTube](https://www.youtube.com/DopeSatan)

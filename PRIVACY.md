# Privacy Policy

Last updated: 20 December 2026

ShortLoom is an open-source tool that makes short videos and uploads them to its owner's own YouTube channel. It isn't a public service: there are no accounts to sign up for, and it doesn't collect data from viewers or from visitors to this page.

Anyone can run their own copy. In this policy, "you" means the person who runs a copy and connects their Google account to it. Each copy keeps its data in places its owner controls, and the developer has no access to other people's copies.

## What it can access

ShortLoom uses YouTube API Services. When you connect your Google account, it asks for permission to:

- **Upload videos** to your channel. It uploads only videos you have approved.
- **View your YouTube account.** It uses this to read your channel's name and check that the connection works.
- **View your YouTube Analytics reports.** It reads the views, average percentage watched, likes and subscribers gained for videos made with ShortLoom.

It never sees your Google password, and it doesn't read your email, contacts or files.

## How the data is used

The data is used to upload your videos, send you a weekly summary, and help choose and write later videos.

## Where it is stored

- **Sign-in keys** are stored in a private `.env` file on your computer. If you use GitHub Actions, they are also stored in your repository's encrypted secrets.
- **Video IDs and statistics** are stored on your computer. If you use GitHub Actions, they are stored in your repository as an encrypted file.

## Who it is shared with

ShortLoom doesn't sell your data or use it for advertising. It sends some of it to the services it needs to work:

- **Google and YouTube** receive your videos, with their titles and descriptions.
- **Telegram** delivers the messages your bot sends you, including the weekly summary.
- **Google Gemini and Groq**, the AI services that help write scripts, may receive the titles and opening lines of past videos, how well they did, and the average percentage watched. They don't receive your sign-in keys. Google may use what is sent to Gemini's free plan to improve its products.
- **GitHub** runs the tool and stores the encrypted file, if you use GitHub Actions.

Each service handles data under its own privacy policy. For Google and YouTube, see the [Google Privacy Policy](https://policies.google.com/privacy). By using ShortLoom with YouTube, you also agree to the [YouTube Terms of Service](https://www.youtube.com/t/terms).

## Removing access and deleting data

- To disconnect ShortLoom, remove it from your [Google account's connections](https://myaccount.google.com/connections). Its sign-in keys then stop working.
- To delete stored data, delete the `state` and `output` folders and the `.env` file. If you use GitHub Actions, also delete the `state` branch, the workflow artifacts and the repository secrets.
- Uploaded videos stay on YouTube until you delete them there. Messages stay in Telegram until you delete them.

## Changes and contact

Changes to this policy are published on this page, with a new date at the top. For questions, [open an issue](https://github.com/utsanjan/ShortLoom/issues). Issues are public, so don't include personal information.
